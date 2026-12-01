"""Regresión de las mejoras de Fase 1 del agente de normatividad (sin red).

- Búsqueda léxica local (BM25) sin preselección por título.
- Búsqueda híbrida: Pinecone + BM25 fusionados por rango recíproco.
- Siglas del dominio y documentos nombrados en la consulta.
- cita_id estable y verificable entre procesos (almacén en disco).
- Contrato de salida que consumen el orquestador y la evaluación.
"""

from __future__ import annotations

import hashlib
import json
import socket
import unicodedata

import pytest
from langchain_core.documents import Document

from proyecto.agents import local_documents
from proyecto.agents.normatividad_consulta import (
    expandir,
    fuentes_mencionadas,
    siglas,
)
from proyecto.agents.normatividad_rag_agent import NormatividadRAGAgent

AVISO_PRIVACIDAD = (
    "AVISO DE PRIVACIDAD INTEGRAL PARA CLIENTES, SUS REPRESENTANTES, USUARIOS Y "
    "PROSPECTOS DE CLIENTES DE BANAMEX (EL AVISO DE PRIVACIDAD).txt"
)
AVISO_LEGAL = "Aviso legal citibanamex.txt"


def _nfc(texto: str) -> str:
    return unicodedata.normalize("NFC", texto or "")


@pytest.fixture(autouse=True)
def _caches_temporales(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_EVIDENCE_CACHE", str(tmp_path / "rag_evidencia.json"))
    monkeypatch.setenv("RAG_LOCAL_INDEX_CACHE", str(tmp_path / "rag_local_index.json"))
    local_documents._index.cache_clear()
    yield
    local_documents._index.cache_clear()


class RetrieverConScore:
    def __init__(self, resultados):
        self.resultados = resultados
        self.llamadas = 0

    def similarity_search_with_score(self, query, k=3):
        self.llamadas += 1
        return list(self.resultados)


def _doc(texto, source, page=1):
    return Document(page_content=texto, metadata={"source": source, "page": page})


def _agente(semanticos, lexicos=None):
    agente = NormatividadRAGAgent(k=3)
    agente._retriever = RetrieverConScore(semanticos)
    agente._vector_store = None
    agente._buscar_lexico = lambda query, k: list(lexicos or [])
    return agente


def _tool(agente, nombre):
    return next(t for t in agente._tools if t.name == nombre)


# --------------------------------------------------------------- consulta


def test_siglas_respetan_mayusculas_en_las_ambiguas():
    assert "condusef" in siglas("¿Qué funciones tiene la condusef?")
    assert "arco" in siglas("¿Qué son los derechos arco?")
    # "une" es también un verbo: solo cuenta en mayúsculas.
    assert "une" not in siglas("La ley une a los usuarios")
    assert "une" in siglas("¿Qué hace la UNE?")
    assert "Defensa de los Usuarios" in expandir("¿Qué funciones tiene la CONDUSEF?")


def test_detecta_documento_nombrado_sin_confundir_avisos():
    fuentes = [AVISO_PRIVACIDAD, AVISO_LEGAL, "afore.pdf"]
    assert fuentes_mencionadas(
        "Según el aviso de privacidad de Banamex, ¿qué datos recaba?", fuentes
    ) == [AVISO_PRIVACIDAD]
    assert fuentes_mencionadas("¿Qué dice el aviso legal?", fuentes) == [AVISO_LEGAL]
    assert fuentes_mencionadas("¿Qué es una AFORE?", fuentes) == ["afore.pdf"]
    assert fuentes_mencionadas("¿Qué es la CNBV?", fuentes) == []


# --------------------------------------------------------------- local


@pytest.mark.parametrize(
    "consulta",
    [
        "¿Qué datos personales recaba Banamex según su aviso de privacidad?",
        "¿Qué dice el aviso de privacidad de Banamex sobre el consentimiento para "
        "tratar o transferir mis datos personales?",
        "Según el aviso de privacidad de Banamex, ¿para qué finalidades se tratan "
        "mis datos personales?",
        "¿Qué son los derechos ARCO?",
    ],
)
def test_local_recupera_el_aviso_de_privacidad(consulta):
    fragmentos = NormatividadRAGAgent()._recuperar_local(consulta)
    assert fragmentos, "el respaldo local debe encontrar el aviso de privacidad"
    if "derechos ARCO" in consulta:
        assert any("ARCO" in fragmento["texto"] for fragmento in fragmentos)
    else:
        assert _nfc(fragmentos[0]["fuente"]) == _nfc(AVISO_PRIVACIDAD)


def test_local_arco_se_acepta_por_frase_aunque_la_fuente_no_coincida():
    fragmentos = NormatividadRAGAgent()._recuperar_local("¿Qué son los derechos ARCO?")
    assert any("ARCO" in fragmento["texto"] for fragmento in fragmentos)
    assert all(fragmento["coincidencia_fuente"] == 0.0 for fragmento in fragmentos)


@pytest.mark.parametrize(
    "consulta",
    [
        "¿Cuál es la capital de Japón?",
        "¿Cuál era la tasa de la Bolsa de Tokio en 1990?",
        "¿Qué dice la ley de criptomonedas de Japón sobre los exchanges?",
    ],
)
def test_local_sigue_rechazando_preguntas_fuera_del_corpus(consulta):
    assert NormatividadRAGAgent()._recuperar_local(consulta) == []


def test_indice_local_se_guarda_en_disco_y_no_relee_archivos(tmp_path, monkeypatch):
    local_documents.retrieve("aviso de privacidad", 3)
    assert (tmp_path / "rag_local_index.json").exists()

    local_documents._index.cache_clear()  # simula un proceso MCP nuevo

    def no_leer(_path):
        raise AssertionError("no debe volver a leer los documentos")

    monkeypatch.setattr(local_documents, "_read_pages", no_leer)
    assert local_documents.retrieve("aviso de privacidad", 3)


def test_reutiliza_los_fragmentos_de_upload_files(tmp_path, monkeypatch):
    carpeta = tmp_path / "corpus"
    carpeta.mkdir()
    archivo = carpeta / "politica.txt"
    archivo.write_text("Texto original de la política de retención.", encoding="utf-8")
    digest = hashlib.sha256(archivo.read_bytes()).hexdigest()
    cache = {
        f"politica.txt|{digest}|config": [
            {
                "page_content": "Fragmento semántico sobre la retención de expedientes.",
                "metadata": {"source": "politica.txt", "document_type": "text"},
            }
        ]
    }
    (carpeta / ".semantic_chunks_cache.json").write_text(json.dumps(cache), encoding="utf-8")
    monkeypatch.setattr(local_documents, "ROOT", carpeta)

    resultado = local_documents.retrieve("retención de expedientes", 3)

    assert resultado[0]["text"] == "Fragmento semántico sobre la retención de expedientes."
    assert resultado[0]["page"] == 1


# --------------------------------------------------------------- híbrido


def test_fusion_trae_el_pasaje_que_solo_encuentra_la_busqueda_lexica():
    circular = [
        (_doc(f"Disposiciones de la CONDUSEF sobre registro {i}.", "CircularUnicadeBancos.pdf", 300 + i), 0.62 - i * 0.01)
        for i in range(3)
    ]
    ley = _doc(
        "La Comisión Nacional para la Protección y Defensa de los Usuarios de "
        "Servicios Financieros tiene las funciones siguientes: atender consultas "
        "y reclamaciones de los usuarios.",
        "LEY DE PROTECCIÓN Y DEFENSA AL USUARIO DE SERVICIOS FINANCIEROS.pdf",
        5,
    )
    agente = _agente(circular, [(ley, None)])

    fragmentos = agente._recuperar("¿Qué funciones tiene la CONDUSEF?")

    fuentes = [fragmento["fuente"] for fragmento in fragmentos]
    assert "LEY DE PROTECCIÓN Y DEFENSA AL USUARIO DE SERVICIOS FINANCIEROS.pdf" in fuentes
    ley_fragmento = next(f for f in fragmentos if f["fuente"].startswith("LEY DE PROTECCIÓN"))
    assert ley_fragmento["origen"] == "lexico"
    diagnostico = agente._cache_diagnosticos["¿Qué funciones tiene la CONDUSEF?"]
    assert diagnostico["siglas_expandidas"] == ["condusef"]
    assert diagnostico["lexico"] == "ok"


def test_pasaje_encontrado_por_ambas_busquedas_se_fusiona_y_sube():
    texto = "Afore Banamex administra la cuenta individual para el retiro."
    agente = _agente(
        [
            (_doc("Requisitos generales para abrir una cuenta de afore.", "afore.pdf", 2), 0.50),
            (_doc(texto, "afore.pdf", 1), 0.45),
        ],
        [(_doc(texto, "afore.pdf", 1), None)],
    )

    fragmentos = agente._recuperar("¿Qué es una afore?")

    assert fragmentos[0]["texto"] == texto
    assert fragmentos[0]["origen"] == "pinecone"
    assert len({f["cita_id"] for f in fragmentos}) == len(fragmentos)


def test_sigla_con_forma_larga_en_el_corpus_no_cuenta_como_ausente():
    ley = _doc(
        "La Comisión Nacional para la Protección y Defensa de los Usuarios de "
        "Servicios Financieros recibe reclamaciones.",
        "ley_usuarios.pdf",
    )
    agente = _agente([(ley, 0.55)])

    fragmentos = agente._recuperar("¿Qué reclamaciones recibe la CONDUSEF?")

    assert fragmentos
    assert agente._cache_diagnosticos["¿Qué reclamaciones recibe la CONDUSEF?"]["entidades_ausentes"] == []


def test_documento_nombrado_gana_al_documento_parecido():
    consulta = "¿Qué datos personales recaba Banamex según su aviso de privacidad?"
    agente = _agente(
        [
            (_doc("Banamex recaba datos personales de los usuarios del portal.", AVISO_LEGAL), 0.58),
            (_doc("Banamex recaba datos personales de identificación y contacto.", AVISO_PRIVACIDAD), 0.52),
        ]
    )

    fragmentos = agente._recuperar(consulta)

    assert fragmentos[0]["fuente"] == AVISO_PRIVACIDAD
    assert fragmentos[0]["fuente_mencionada"] is True


def test_si_pinecone_falla_no_mezcla_lexico_y_deja_el_respaldo_a_procesar():
    class Caido:
        def similarity_search_with_score(self, query, k=3):
            raise ConnectionError("sin red")

    agente = NormatividadRAGAgent()
    agente._retriever = Caido()
    llamadas = []
    agente._buscar_lexico = lambda query, k: llamadas.append(query) or []

    assert agente._recuperar("¿Qué son los derechos ARCO?") == []
    assert llamadas == []
    assert agente._cache_diagnosticos["¿Qué son los derechos ARCO?"]["error"] == "ConnectionError"


class VectorStoreFalso:
    """Imita PineconeVectorStore: embeddings + búsqueda por vector con filtro."""

    def __init__(self):
        self.embebidos = 0
        self.filtros = []

        class Embeddings:
            def embed_query(inner, query):
                self.embebidos += 1
                return [0.1, 0.2]

        self.embeddings = Embeddings()

    def similarity_search_by_vector_with_score(self, vector, *, k=4, **kwargs):
        self.filtros.append(kwargs.get("filter"))
        if kwargs.get("filter"):
            return [(_doc("Banamex recaba datos personales de identificación.", AVISO_PRIVACIDAD), 0.45)]
        return [(_doc("Banamex recaba datos personales del portal.", AVISO_LEGAL), 0.55)]


def test_documento_nombrado_agrega_busqueda_filtrada_con_un_solo_embedding():
    agente = NormatividadRAGAgent(k=3)
    agente._vector_store = VectorStoreFalso()
    agente._buscar_lexico = lambda query, k: []

    fragmentos = agente._recuperar(
        "¿Qué datos personales recaba Banamex según su aviso de privacidad?"
    )

    store = agente._vector_store
    assert store.embebidos == 1
    assert store.filtros[0] is None
    assert _nfc(AVISO_PRIVACIDAD) in {_nfc(f) for f in store.filtros[1]["source"]["$in"]}
    assert fragmentos[0]["fuente"] == AVISO_PRIVACIDAD


def test_sin_evidencia_con_hibrido_activo_no_repite_la_busqueda_local(monkeypatch):
    agente = _agente([(_doc("La ley protege los datos personales.", "ley.pdf"), 0.43)])
    # Esta prueba valida el flujo híbrido, no el coste de escanear el corpus
    # real en disco (que puede agotar el timeout de 12 s del worker).
    agente.hibrido = True
    monkeypatch.setattr(agente, "_fuentes_disponibles", lambda: [])
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: _Conexion())
    monkeypatch.setattr(
        agente, "_recuperar_local",
        lambda consulta: pytest.fail("no debe repetir la búsqueda local"),
    )

    salida = agente.procesar("¿Qué dice la ley de datos personales de Japón?")

    assert salida.startswith("Sin evidencia documental suficiente")
    assert "japon" in salida


class _Conexion:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


# --------------------------------------------------------------- citas


def test_cita_id_estable_entre_consultas_e_instancias():
    texto = "Artículo 65. Las reclamaciones deberán presentarse dentro del término de dos años."
    resultados = [(_doc(texto, "ley_servicios.pdf", 22), 0.53)]

    primero = _agente(resultados)._recuperar("plazo para presentar una reclamación")
    segundo = _agente(resultados)._recuperar("término para presentar reclamaciones")

    assert primero[0]["cita_id"] == segundo[0]["cita_id"]


def test_verificar_cita_por_id_funciona_en_otro_proceso():
    texto = "Artículo 65. Las reclamaciones deberán presentarse dentro del término de dos años."
    consulta = "plazo para presentar una reclamación"
    origen = _agente([(_doc(texto, "ley_servicios.pdf", 22), 0.53)])
    evidencia = json.loads(_tool(origen, "buscar_evidencia").invoke({"query": consulta}))
    cita_id = evidencia["fragmentos"][0]["cita_id"]

    # Una instancia nueva = un subproceso MCP nuevo: sin memoria compartida.
    nuevo = _agente([])
    resultado = json.loads(
        _tool(nuevo, "verificar_cita").invoke(
            {"cita": "Las reclamaciones deberán presentarse", "cita_id": cita_id}
        )
    )

    assert resultado["existe"] is True
    assert resultado["fuente"] == "ley_servicios.pdf"
    assert nuevo._retriever.llamadas == 0


def test_almacen_no_guarda_la_consulta_del_usuario(tmp_path):
    consulta = "mi correo es juan@example.com, ¿qué plazo hay para presentar una reclamación?"
    agente = _agente([
        (_doc("Las reclamaciones deberán presentarse por correo en un plazo de dos años.", "ley.pdf"), 0.60)
    ])
    assert agente._recuperar(consulta)

    contenido = (tmp_path / "rag_evidencia.json").read_text(encoding="utf-8")
    assert "juan" not in contenido
    assert "dos años" in contenido


def test_caches_en_memoria_tienen_limite():
    agente = _agente([(_doc("Afore Banamex: cuenta individual para el retiro.", "afore.pdf"), 0.30)])
    limite = agente._cache_consultas.maximo
    for i in range(limite + 10):
        agente._recuperar(f"afore {i}")
    assert len(agente._cache_consultas) == limite
    assert len(agente._cache_diagnosticos) == limite


# --------------------------------------------------------------- contrato


def test_salida_conserva_el_formato_que_lee_el_orquestador():
    agente = _agente(
        [(_doc("Afore Banamex: cuenta individual para el retiro.", "afore.pdf", 3), 0.30)],
        [(_doc("La afore administra el ahorro para el retiro del trabajador.", "afore.pdf", 4), None)],
    )

    texto = _tool(agente, "buscar_normatividad").invoke({"query": "¿Qué es una afore?"})

    from evaluacion_agentes.reglas import fuentes_en

    assert fuentes_en(texto) == ["afore.pdf, página 3", "afore.pdf, página 4"]
    bloques = texto.split("\n\n---\n\n")
    assert len(bloques) == 2
    assert all(bloque.startswith("FUENTE: ") and "(score " in bloque for bloque in bloques)

    perfil = pytest.importorskip("proyecto.orchestration.perfil_respuesta")
    evidencia = perfil.evidencia_documental_rag(texto)
    assert [e["source"] for e in evidencia] == ["afore.pdf, página 3", "afore.pdf, página 4"]
