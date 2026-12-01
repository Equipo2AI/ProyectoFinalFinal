# Normatividad / RAG Agent — Semantic search in documents.
# Domain: policies, manuals, business rules, semantic memory.
#
# Recuperación híbrida: Pinecone (semántica) + BM25 sobre el corpus local
# (léxica), fusionadas por rango recíproco (RRF) y filtradas con las mismas
# reglas de relevancia. El agente no usa LLM: devuelve fragmentos literales
# con su fuente; el orquestador redacta la respuesta.

import hashlib
import json
import os
import re
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.documents import Document
from langchain_core.tools import tool
from langchain_pinecone import PineconeEmbeddings, PineconeVectorStore

from proyecto.agents.normatividad_consulta import (
    expandir,
    fuentes_mencionadas,
    siglas,
    variantes_unicode,
)
from proyecto.config.models import modelo_de

load_dotenv()

_REPO = Path(__file__).resolve().parents[2]


def _env_float(nombre: str, defecto: float) -> float:
    try:
        valor = float(os.getenv(nombre, str(defecto)))
    except (TypeError, ValueError):
        return defecto
    return min(max(valor, 0.0), 1.0)


def _env_int(nombre: str, defecto: int) -> int:
    try:
        return max(1, int(os.getenv(nombre, str(defecto))))
    except (TypeError, ValueError):
        return defecto


def _env_bool(nombre: str, defecto: bool) -> bool:
    valor = os.getenv(nombre)
    if valor is None or not valor.strip():
        return defecto
    return valor.strip().lower() not in {"0", "false", "no", "off"}


def _env_ruta(nombre: str, defecto: str) -> Path | None:
    valor = os.getenv(nombre, defecto).strip()
    if valor in {"", "0", "false", "False"}:
        return None
    ruta = Path(valor)
    return ruta if ruta.is_absolute() else _REPO / ruta


_PALABRAS_VACIAS = {
    "que", "cual", "cuales", "como", "cuanto", "cuantos", "cuanta",
    "cuantas", "donde", "cuando", "por", "para", "sobre", "entre",
    "segun", "desde", "hasta", "con", "sin", "los", "las", "del",
    "una", "uno", "unos", "unas", "este", "esta", "estos", "estas",
    "ese", "esa", "esos", "esas", "sus", "mi", "mis", "tu", "tus",
    "su", "nuestro", "nuestra", "es", "son", "ser", "estan", "hay",
    "tiene", "tienen", "hace", "hacen", "dice", "decir", "habla",
    "hablar", "trata", "tratar", "tema", "al", "el", "la", "lo",
    "establece", "establecen", "establecer", "disposicion",
    "disposiciones", "contiene", "contienen", "indica", "indican",
    "senala", "senalar", "regula", "regulan", "aplica", "aplican",
    "dispone", "disponen", "define", "definen", "menciona",
    "mencionan",
}

# Términos que no sirven para detectar un tema ausente: aparecen en casi
# todo el corpus normativo y no distinguen una consulta de otra.
_TERMINOS_GENERICOS = {
    "ley", "norma", "normativa", "documento", "persona", "defensa",
    "usuario", "servicio", "financiero", "tratamiento", "dice",
    "decir", "habla", "hablar", "trata", "tratar", "tema",
    "funciona", "funcionar", "requisito", "plazo", "condicion",
    "concepto", "significa", "significado",
}

# Una sigla cuenta como presente si aparece su forma larga en al menos esta
# proporción de términos ("Comisión Nacional para la Protección..." = CONDUSEF).
_PROPORCION_EQUIVALENCIA = 0.6

# Límites de las cachés en memoria (el proceso de la UI vive mucho tiempo).
_MAX_CONSULTAS = 128
_MAX_EVIDENCIA = 1024


def _normalizar_texto(texto: str) -> str:
    normalizado = unicodedata.normalize("NFKD", texto or "").casefold()
    return "".join(c for c in normalizado if not unicodedata.combining(c))


def _singular(palabra: str) -> str:
    if len(palabra) > 4 and palabra.endswith("es"):
        return palabra[:-2]
    if len(palabra) > 3 and palabra.endswith("s"):
        return palabra[:-1]
    return palabra


def _secuencia(texto: str) -> list[str]:
    """Términos en orden de aparición (misma normalización que _terminos)."""
    palabras = re.findall(r"[a-z0-9]{3,}", _normalizar_texto(texto))
    return [
        _singular(palabra)
        for palabra in palabras
        if palabra not in _PALABRAS_VACIAS
    ]


def _terminos(texto: str) -> set[str]:
    return set(_secuencia(texto))


def _contiene(
    terminos_texto: set[str],
    termino: str,
    equivalencias: dict[str, set[str]] | None = None,
) -> bool:
    """Coincidencia exacta, por raíz morfológica compartida o por equivalencia.

    La raíz cubre variantes como "presentar"/"presentarse" o
    "documento"/"documentación" sin mantener un diccionario de sinónimos.
    La equivalencia cubre siglas del glosario (CONDUSEF -> forma larga).
    """
    if termino in terminos_texto:
        return True
    if len(termino) >= 6:
        raiz = termino[:6]
        if any(candidato.startswith(raiz) for candidato in terminos_texto):
            return True
    grupo = (equivalencias or {}).get(termino)
    if not grupo:
        return False
    presentes = sum(1 for alterno in grupo if _contiene(terminos_texto, alterno))
    return presentes / len(grupo) >= _PROPORCION_EQUIVALENCIA


def _entidades_consulta(texto: str) -> set[str]:
    """Nombres propios, siglas y cifras que deben existir en el corpus.

    No intenta identificar verbos de intención como "necesito", "mover" o
    "estoy": esos los resuelve el score semántico. Solo marca señales duras
    (por ejemplo "Japón", "AFORE" o una cifra) que, si faltan, indican que la
    consulta probablemente está fuera del corpus.
    """
    tokens = re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+", texto or "")
    entidades: set[str] = set()
    for token in tokens:
        if not any(caracter.isalpha() for caracter in token):
            if len(token) >= 2 and token.isdigit():
                entidades.add(token)
            continue
        if token.isupper() and len(token) >= 2:
            entidades.add(_singular(_normalizar_texto(token)))
            continue
        normalizado = _normalizar_texto(token)
        if token[0].isupper() and normalizado not in _PALABRAS_VACIAS:
            entidades.add(_singular(normalizado))
    return entidades


def _equivalencias(query: str) -> dict[str, set[str]]:
    """Sigla de la consulta (como término) -> términos de su forma larga."""
    return {
        _singular(sigla): _terminos(forma_larga)
        for sigla, forma_larga in siglas(query).items()
        if _terminos(forma_larga)
    }


def _cobertura(
    terminos_consulta: set[str],
    terminos_texto: set[str],
    equivalencias: dict[str, set[str]] | None = None,
) -> float:
    if not terminos_consulta:
        return 0.0
    encontrados = sum(
        1
        for termino in terminos_consulta
        if _contiene(terminos_texto, termino, equivalencias)
    )
    return encontrados / len(terminos_consulta)


def _coincidencia_fuente(terminos_consulta: set[str], fuente: str) -> float:
    return _cobertura(terminos_consulta, _terminos(fuente))


def _pares(secuencia: list[str]) -> set[tuple[str, str]]:
    return {(a[:6], b[:6]) for a, b in zip(secuencia, secuencia[1:])}


def _nfc(texto: str) -> str:
    return unicodedata.normalize("NFC", str(texto or ""))


class _CacheLimitado(OrderedDict):
    """Diccionario LRU: al superar `maximo` descarta lo más antiguo."""

    def __init__(self, maximo: int):
        super().__init__()
        self.maximo = maximo

    def __setitem__(self, clave, valor):
        if clave in self:
            self.move_to_end(clave)
        super().__setitem__(clave, valor)
        while len(self) > self.maximo:
            self.popitem(last=False)


class _AlmacenEvidencia:
    """Evidencia recuperada, en disco, para verificar citas entre llamadas MCP.

    Cada llamada MCP corre en un proceso nuevo, así que la caché en memoria no
    sobrevive entre `buscar_evidencia` y `verificar_cita`. Solo guarda
    fragmentos del corpus (texto público y su ubicación), nunca la consulta del
    usuario. Es best-effort: si no se puede leer o escribir, se ignora.
    """

    def __init__(self, ruta: Path | None, ttl: int, maximo: int = 2000):
        self.ruta = ruta
        self.ttl = ttl
        self.maximo = maximo

    def _leer(self) -> dict:
        if self.ruta is None:
            return {}
        try:
            datos = json.loads(self.ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(datos, dict) or datos.get("version") != 1:
            return {}
        return datos.get("fragmentos") or {}

    def guardar(self, fragmentos: list[dict]) -> None:
        if self.ruta is None or not fragmentos:
            return
        ahora = time.time()
        vigentes = {
            cita_id: entrada
            for cita_id, entrada in self._leer().items()
            if ahora - float(entrada.get("t", 0)) <= self.ttl
        }
        for fragmento in fragmentos:
            vigentes[fragmento["cita_id"]] = {"t": ahora, "f": fragmento}
        if len(vigentes) > self.maximo:
            recientes = sorted(vigentes.items(), key=lambda par: par[1]["t"])
            vigentes = dict(recientes[-self.maximo:])
        try:
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal = self.ruta.with_name(f"{self.ruta.name}.{os.getpid()}.tmp")
            temporal.write_text(
                json.dumps(
                    {"version": 1, "fragmentos": vigentes},
                    ensure_ascii=False,
                    default=str,
                ),
                encoding="utf-8",
            )
            os.replace(temporal, self.ruta)
        except OSError:
            pass

    def obtener(self, cita_id: str) -> dict | None:
        entrada = self._leer().get(cita_id)
        if not entrada or time.time() - float(entrada.get("t", 0)) > self.ttl:
            return None
        return entrada.get("f")


class NormatividadRAGAgent:
    def __init__(self, k: int = 3):
        self.nombre = "normatividad_rag"
        self.descripcion = "Búsqueda semántica sobre documentación normativa (RAG)."
        self.modelo = modelo_de("normatividad_rag")
        self.modelo_embeddings = "llama-text-embed-v2"  # debe coincidir con el usado al indexar
        self.k = k
        self.candidate_k = max(self.k, _env_int("RAG_CANDIDATES", 12))
        self.min_score = _env_float("RAG_MIN_SCORE", 0.25)
        self.strong_score = _env_float("RAG_STRONG_SCORE", 0.70)
        self.min_coverage = _env_float("RAG_MIN_COVERAGE", 0.35)
        self.min_source_match = _env_float("RAG_MIN_SOURCE_MATCH", 0.50)
        # Sin score semántico (corpus local), un pasaje de un documento que la
        # consulta no nombra se acepta solo si contiene una frase de la
        # consulta ("derechos ARCO") y esta proporción de términos distintivos.
        self.min_local_coverage = _env_float("RAG_LOCAL_MIN_COVERAGE", 0.50)
        # Mitad léxica de la búsqueda híbrida (BM25 sobre data_governance_files).
        self.hibrido = _env_bool("RAG_HYBRID", True)
        self.fusion_k = _env_int("RAG_FUSION_K", 60)

        # Los componentes pesados se crean al primer uso, para que importar
        # este módulo dentro de la arquitectura mayor no requiera Pinecone/Ollama.
        self._retriever = None
        self._vector_store = None
        self._cache_evidencia: dict[str, dict] = _CacheLimitado(_MAX_EVIDENCIA)
        # Una sola recuperación por consulta: buscar_normatividad,
        # buscar_evidencia y verificar_cita comparten estos fragmentos.
        self._cache_consultas: dict[str, list[dict]] = _CacheLimitado(_MAX_CONSULTAS)
        self._cache_diagnosticos: dict[str, dict] = _CacheLimitado(_MAX_CONSULTAS)
        self._almacen = _AlmacenEvidencia(
            _env_ruta("RAG_EVIDENCE_CACHE", "proyecto/data/rag_evidencia.json"),
            _env_int("RAG_EVIDENCE_TTL", 86400),
        )
        self._tools = list(self._crear_herramientas_busqueda())
        self.herramientas = [herramienta.name for herramienta in self._tools]

    def _get_retriever(self):
        if self._retriever is None:
            # Embeddings hospedados por Pinecone (usa PINECONE_API_KEY del entorno).
            vector_store = PineconeVectorStore(
                index_name=os.environ["INDEX_NAME"],
                embedding=PineconeEmbeddings(model=self.modelo_embeddings),
            )
            self._vector_store = vector_store
            self._retriever = vector_store.as_retriever(
                search_kwargs={"k": self.candidate_k},
            )
        return self._retriever

    # ------------------------------------------------------------ fuentes

    @staticmethod
    def _fuentes_disponibles() -> list[str]:
        try:
            from proyecto.agents.local_documents import available_sources

            return available_sources()
        except Exception:  # noqa: BLE001 - sin corpus local no hay alias
            return []

    def _fuentes_mencionadas(self, query: str) -> set[str]:
        return {
            _nfc(fuente)
            for fuente in fuentes_mencionadas(query, self._fuentes_disponibles())
        }

    # ------------------------------------------------------------ búsqueda

    def _buscar_con_score(self, query: str, consulta_original: str | None = None):
        """Devuelve documentos y score semántico; tolera retrievers sin score.

        Si la consulta nombra un documento del corpus, agrega una segunda
        búsqueda filtrada a ese documento con el mismo vector de consulta.
        """
        if self._vector_store is None:
            self._get_retriever()
        if self._vector_store is not None:
            return self._buscar_pinecone(query, consulta_original or query)
        retriever = self._retriever
        if hasattr(retriever, "similarity_search_with_score"):
            return retriever.similarity_search_with_score(
                query, k=self.candidate_k
            )
        documentos = retriever.invoke(query) if retriever is not None else []
        return [(documento, None) for documento in documentos or []]

    def _buscar_pinecone(self, query: str, consulta_original: str):
        store = self._vector_store
        embeddings = getattr(store, "embeddings", None)
        por_vector = getattr(store, "similarity_search_by_vector_with_score", None)
        if embeddings is None or por_vector is None:
            return store.similarity_search_with_score(query, k=self.candidate_k)

        vector = embeddings.embed_query(query)
        resultados = list(por_vector(vector, k=self.candidate_k))
        mencionadas = self._fuentes_mencionadas(consulta_original)
        if not mencionadas:
            return resultados
        filtro = {
            "source": {
                "$in": [
                    variante
                    for fuente in sorted(mencionadas)
                    for variante in variantes_unicode(fuente)
                ]
            }
        }
        try:
            adicionales = por_vector(vector, k=self.k, filter=filtro)
        except Exception:  # noqa: BLE001 - el filtro es una mejora opcional
            return resultados
        vistos = {self._clave_texto(doc) for doc, _ in resultados}
        for doc, score in adicionales or []:
            if self._clave_texto(doc) not in vistos:
                resultados.append((doc, score))
        return resultados

    def _buscar_lexico(self, query: str, k: int) -> list:
        """Candidatos BM25 del corpus local, sin red ni score semántico."""
        from proyecto.agents.local_documents import retrieve

        return [
            (
                Document(
                    page_content=documento.get("text", ""),
                    metadata={
                        "source": documento.get("source", "desconocida"),
                        "page": documento.get("page"),
                        "row": documento.get("row"),
                    },
                ),
                None,
            )
            for documento in retrieve(query, k) or []
        ]

    @staticmethod
    def _clave_texto(doc) -> tuple:
        metadata = doc.metadata or {}
        return (
            _nfc(metadata.get("source", "desconocida")),
            _normalizar_texto(re.sub(r"\s+", " ", str(doc.page_content or "")))[:300],
        )

    # ------------------------------------------------------------ fragmentos

    def _fragmento(
        self,
        doc,
        indice: int,
        score=None,
        metricas: dict | None = None,
    ) -> dict:
        metricas = metricas or {}
        metadata = doc.metadata or {}
        fuente = metadata.get("source", "desconocida")
        pagina = metadata.get("page")
        fila = metadata.get("row")
        if isinstance(pagina, float) and pagina.is_integer():
            pagina = int(pagina)
        if isinstance(fila, float) and fila.is_integer():
            fila = int(fila)
        texto = str(doc.page_content or "")
        # El id depende solo del contenido y su ubicación (no del rango), así
        # que el mismo pasaje conserva su cita_id entre consultas y procesos.
        semilla = f"{_nfc(fuente)}|{pagina}|{fila}|{texto}"
        cita_id = hashlib.sha256(semilla.encode("utf-8")).hexdigest()[:16]
        fragmento = {
            "cita_id": cita_id,
            "fuente": fuente,
            "pagina": pagina,
            "fila": fila,
            "texto": texto,
            "score_semantico": (
                round(float(score), 4) if score is not None else None
            ),
            "score_hibrido": round(float(metricas.get("score_hibrido", 0.0)), 4),
            "score_fusion": round(float(metricas.get("score_fusion", 0.0)), 6),
            "cobertura": round(float(metricas.get("cobertura", 0.0)), 4),
            "coincidencia_fuente": round(
                float(metricas.get("coincidencia_fuente", 0.0)), 4
            ),
            "cobertura_distintiva": round(
                float(metricas.get("cobertura_distintiva", 0.0)), 4
            ),
            "coincidencia_fuente_distintiva": round(
                float(metricas.get("coincidencia_fuente_distintiva", 0.0)), 4
            ),
            "fuente_mencionada": bool(metricas.get("fuente_mencionada", False)),
            "origen": metricas.get(
                "origen", "pinecone" if score is not None else "local"
            ),
        }
        self._cache_evidencia[cita_id] = fragmento
        return fragmento

    def _puntuar(
        self,
        terminos_consulta: set[str],
        doc,
        score,
        origen: str,
        equivalencias: dict[str, set[str]] | None = None,
        mencionadas: set[str] | None = None,
        pares_consulta: set[tuple[str, str]] | None = None,
        entidades: set[str] | None = None,
    ) -> dict:
        metadata = doc.metadata or {}
        texto = str(doc.page_content or "")
        fuente = str(metadata.get("source", "desconocida"))
        secuencia = _secuencia(texto)
        terminos_texto = set(secuencia)
        terminos_fuente = _terminos(fuente)
        cobertura = _cobertura(terminos_consulta, terminos_texto, equivalencias)
        coincidencia = _cobertura(terminos_consulta, terminos_fuente)
        distintivos = terminos_consulta - _TERMINOS_GENERICOS
        cobertura_distintiva = _cobertura(distintivos, terminos_texto, equivalencias)
        fuente_distintiva = _cobertura(distintivos, terminos_fuente)
        mencionada = _nfc(fuente) in (mencionadas or set())
        semantico = float(score) if score is not None else None
        base = semantico if semantico is not None else 0.0
        return {
            "doc": doc,
            "score_semantico": semantico,
            "cobertura": cobertura,
            "coincidencia_fuente": coincidencia,
            "cobertura_distintiva": cobertura_distintiva,
            "coincidencia_fuente_distintiva": fuente_distintiva,
            "fuente_mencionada": mencionada,
            # Una frase de la consulta ("derechos ARCO", "datos personales")
            # aparece tal cual en el pasaje, o aparece la forma larga de una
            # sigla de la consulta ("Comisión Nacional para la Protección...").
            "frase": bool((pares_consulta or set()) & _pares(secuencia))
            or any(
                sum(1 for t in grupo if _contiene(terminos_texto, t)) / len(grupo)
                >= _PROPORCION_EQUIVALENCIA
                for grupo in (equivalencias or {}).values()
                if len(grupo) >= 2
            ),
            "entidades_en_texto": all(
                _contiene(terminos_texto, entidad, equivalencias)
                for entidad in entidades or set()
            ),
            # El score semántico manda; la cobertura y la fuente desempatan y
            # corrigen casos como "crédito hipotecario" o "afore". Nombrar el
            # documento en la consulta le da una ventaja moderada.
            "score_hibrido": (
                base + 0.05 * cobertura + 0.15 * coincidencia
                + (0.10 if mencionada else 0.0)
            ),
            "origen": origen,
            "rango_lexico": None,
            "terminos_texto": terminos_texto,
            "terminos_fuente": terminos_fuente,
        }

    def _es_duplicado(self, candidato: dict, existentes: list[dict]) -> dict | None:
        """Mismo pasaje recuperado por Pinecone y por BM25 (aunque se corte distinto)."""
        fuente, texto = self._clave_texto(candidato["doc"])
        muestra = texto[:150]
        for existente in existentes:
            fuente_e, texto_e = self._clave_texto(existente["doc"])
            if fuente_e != fuente:
                continue
            completo_e = _normalizar_texto(
                re.sub(r"\s+", " ", str(existente["doc"].page_content or ""))
            )
            completo = _normalizar_texto(
                re.sub(r"\s+", " ", str(candidato["doc"].page_content or ""))
            )
            if muestra and (muestra in completo_e or texto_e[:150] in completo):
                return existente
        return None

    def _aceptar(self, candidato: dict, entidades_ausentes: list[str], distintivos: set[str]) -> bool:
        score = candidato["score_semantico"]
        cobertura = candidato["cobertura"]
        # Nombrar el documento en la consulta equivale a coincidir con su fuente.
        fuente = 1.0 if candidato["fuente_mencionada"] else candidato["coincidencia_fuente"]
        origen = candidato["origen"]

        # Una entidad dura ausente (nombre propio, sigla o cifra) sí es
        # señal de consulta fuera del corpus. Las palabras de intención no
        # entran aquí porque no se detectan como entidades.
        if entidades_ausentes and (score is None or score < self.strong_score):
            return False

        # Un fragmento que solo comparte términos genéricos ("plazo",
        # "ley", "usuario") no responde a la parte distintiva de la
        # consulta. El umbral es bajo para no castigar la intención.
        if distintivos and max(
            candidato["cobertura_distintiva"],
            candidato["coincidencia_fuente_distintiva"],
        ) < 0.34:
            return False

        if score is None:
            if origen in {"local", "lexico"}:
                # Sin score semántico, compartir palabras sueltas no basta
                # (por ejemplo, "capital" y "Francia" en un documento
                # financiero). Se acepta si la fuente coincide o se nombra, o
                # si el pasaje contiene una frase de la consulta, sus
                # entidades y la mayoría de sus términos distintivos.
                por_fuente = (
                    fuente >= self.min_source_match
                    and cobertura >= self.min_coverage
                )
                por_contenido = (
                    candidato["frase"]
                    and candidato["entidades_en_texto"]
                    and candidato["cobertura_distintiva"] >= self.min_local_coverage
                    and cobertura >= self.min_coverage
                )
                return por_fuente or por_contenido
            # Un retriever inyectado sin scores (pruebas/legacy) se acepta
            # por cobertura léxica para no romper su contrato.
            return cobertura >= self.min_coverage or fuente >= self.min_source_match

        if score < self.min_score:
            # Los scores bajos se aceptan si la fuente o el texto
            # coinciden de forma clara con la consulta.
            if not (
                fuente >= max(self.min_source_match, 0.75)
                and cobertura >= max(self.min_coverage, 0.50)
            ):
                return False
        return (
            cobertura >= self.min_coverage
            or fuente >= self.min_source_match
            or score >= self.strong_score
        )

    def _filtrar_candidatos(
        self,
        query: str,
        resultados: list,
        origen: str = "pinecone",
        lexicos: list | None = None,
    ) -> tuple[list[dict], dict]:
        """Filtra y ordena candidatos.

        `resultados` son los candidatos principales (Pinecone, o el corpus
        local con origen "local"). `lexicos` son candidatos BM25 adicionales
        en orden de relevancia: si repiten un pasaje se fusionan con él, si no
        entran con origen "lexico".
        """
        terminos_consulta = _terminos(query)
        equivalencias = _equivalencias(query)
        mencionadas = self._fuentes_mencionadas(query)
        entidades = _entidades_consulta(query)
        distintivos = terminos_consulta - _TERMINOS_GENERICOS
        pares_consulta = {
            par
            for par in _pares(_secuencia(query))
            if par[0] in {t[:6] for t in distintivos}
            or par[1] in {t[:6] for t in distintivos}
        }

        def puntuar(doc, score, origen_candidato):
            return self._puntuar(
                terminos_consulta, doc, score, origen_candidato,
                equivalencias, mencionadas, pares_consulta, entidades,
            )

        candidatos = [puntuar(doc, score, origen) for doc, score in resultados or []]
        if origen == "local":
            for posicion, candidato in enumerate(candidatos):
                candidato["rango_lexico"] = posicion
        principales = len(candidatos)
        for posicion, (doc, _) in enumerate(lexicos or []):
            nuevo = puntuar(doc, None, "lexico")
            existente = self._es_duplicado(nuevo, candidatos)
            if existente is not None:
                if existente["rango_lexico"] is None:
                    existente["rango_lexico"] = posicion
                continue
            nuevo["rango_lexico"] = posicion
            candidatos.append(nuevo)

        terminos_corpus: set[str] = set()
        for candidato in candidatos:
            terminos_corpus |= candidato["terminos_texto"]
            terminos_corpus |= candidato["terminos_fuente"]

        ausentes = sorted(
            termino
            for termino in distintivos
            if not _contiene(terminos_corpus, termino, equivalencias)
        )
        entidades_ausentes = sorted(
            entidad
            for entidad in entidades
            if not _contiene(terminos_corpus, entidad, equivalencias)
        )

        # Las palabras de intención ("necesito", "mover", "estoy") no deben
        # bloquear una consulta: el score semántico ya las pondera. Si faltan,
        # solo restan un poco al score híbrido; no se usa una lista manual de
        # sinónimos ni se exige que todas aparezcan en el corpus.
        if distintivos:
            proporcion_ausente = len(ausentes) / len(distintivos)
            for candidato in candidatos:
                candidato["score_hibrido"] = max(
                    0.0,
                    candidato["score_hibrido"] - 0.10 * proporcion_ausente,
                )

        aceptados = [
            candidato
            for candidato in candidatos
            if self._aceptar(candidato, entidades_ausentes, distintivos)
        ]

        # Fusión por rango recíproco: cada lista (semántica y léxica) aporta
        # 1 / (fusion_k + rango). Un pasaje que ambas encuentran sube; uno que
        # solo encuentra la búsqueda léxica (siglas, artículos, nombres
        # exactos) puede competir con los semánticos en lugar de quedar
        # siempre detrás.
        semanticos = sorted(
            (c for c in aceptados if c["origen"] not in {"local", "lexico"}),
            key=lambda c: (c["score_hibrido"], c["score_semantico"] or 0.0),
            reverse=True,
        )
        lexicos_aceptados = sorted(
            (c for c in aceptados if c["rango_lexico"] is not None),
            key=lambda c: c["rango_lexico"],
        )
        for candidato in aceptados:
            candidato["score_fusion"] = 0.0
        for lista in (semanticos, lexicos_aceptados):
            for posicion, candidato in enumerate(lista, start=1):
                candidato["score_fusion"] += 1.0 / (self.fusion_k + posicion)

        aceptados.sort(
            key=lambda candidato: (
                candidato["score_fusion"],
                candidato["score_hibrido"],
                candidato["score_semantico"] or 0.0,
            ),
            reverse=True,
        )

        fragmentos: list[dict] = []
        elegidos: list[dict] = []
        vistos: set[tuple] = set()
        for candidato in aceptados:
            doc = candidato["doc"]
            metadata = doc.metadata or {}
            texto = str(doc.page_content or "")
            clave = (
                metadata.get("source", "desconocida"),
                metadata.get("page"),
                metadata.get("row"),
                _normalizar_texto(texto)[:300],
            )
            if clave in vistos or self._es_duplicado(candidato, elegidos):
                continue
            vistos.add(clave)
            elegidos.append(candidato)
            fragmentos.append(
                self._fragmento(
                    doc,
                    len(fragmentos),
                    candidato["score_semantico"],
                    candidato,
                )
            )
            if len(fragmentos) >= self.k:
                break

        motivo = "ok"
        if not candidatos:
            motivo = "sin_candidatos"
        elif not fragmentos:
            motivo = (
                "entidad_ausente"
                if entidades_ausentes
                else "bajo_umbral"
            )

        diagnostico = {
            "candidatos": len(candidatos),
            "candidatos_principales": principales,
            "candidatos_lexicos": len(lexicos or []),
            "aceptados": len(fragmentos),
            "descartados": len(candidatos) - len(fragmentos),
            "ausentes": ausentes,
            "entidades_ausentes": entidades_ausentes,
            "fuentes_mencionadas": sorted(mencionadas),
            "siglas_expandidas": sorted(equivalencias),
            "motivo": motivo,
            "umbrales": {
                "min_score": self.min_score,
                "strong_score": self.strong_score,
                "min_coverage": self.min_coverage,
                "min_source_match": self.min_source_match,
                "min_local_coverage": self.min_local_coverage,
            },
        }
        return fragmentos, diagnostico

    def _desde_cache(self, clave: str) -> list[dict] | None:
        fragmentos = self._cache_consultas.get(clave)
        if fragmentos is None:
            return None
        return [dict(fragmento) for fragmento in fragmentos]

    def _guardar_consulta(self, clave: str, fragmentos: list[dict], diagnostico: dict) -> None:
        # Se guarda una copia por consulta: el mismo pasaje puede tener otros
        # scores en otra consulta y comparte cita_id.
        self._cache_consultas[clave] = [dict(fragmento) for fragmento in fragmentos]
        self._cache_diagnosticos[clave] = diagnostico
        self._almacen.guardar(fragmentos)

    def _recuperar(self, query: str) -> list[dict]:
        clave = (query or "").strip()
        cache = self._desde_cache(clave)
        if cache is not None:
            return cache

        error = None
        try:
            resultados = self._buscar_con_score(expandir(clave), clave)
        except Exception as exc:  # noqa: BLE001 - la recuperación remota es best-effort
            resultados = []
            error = type(exc).__name__

        # Si Pinecone falló no se mezcla el corpus local aquí: `procesar`
        # hace el respaldo local explícito y lo declara en la respuesta.
        lexicos, estado_lexico = [], "desactivado"
        if self.hibrido and error is None:
            try:
                lexicos = self._buscar_lexico(clave, self.candidate_k)
                estado_lexico = "ok"
            except Exception:  # noqa: BLE001 - el corpus local es best-effort
                estado_lexico = "no_disponible"

        fragmentos, diagnostico = self._filtrar_candidatos(
            clave, resultados, "pinecone", lexicos
        )
        diagnostico["lexico"] = estado_lexico
        if error:
            diagnostico["error"] = error
        self._guardar_consulta(clave, fragmentos, diagnostico)
        return fragmentos

    def _recuperar_local(self, query: str) -> list[dict]:
        """Fallback léxico (BM25) con el mismo filtro híbrido, sin red."""
        clave = (query or "").strip()
        cache = self._desde_cache(clave)
        if cache is not None:
            return cache

        error = None
        try:
            resultados = self._buscar_lexico(clave, self.candidate_k)
        except Exception as exc:  # noqa: BLE001 - el corpus local es best-effort
            resultados = []
            error = type(exc).__name__

        fragmentos, diagnostico = self._filtrar_candidatos(
            clave, resultados, "local"
        )
        if error:
            diagnostico["error"] = error
        self._guardar_consulta(clave, fragmentos, diagnostico)
        return fragmentos

    @staticmethod
    def _etiqueta_score(fragmento: dict) -> str:
        partes = []
        if fragmento.get("score_hibrido") is not None:
            partes.append(f"híbrido {fragmento['score_hibrido']:.4f}")
        if fragmento.get("score_semantico") is not None:
            partes.append(f"semántico {fragmento['score_semantico']:.4f}")
        if not partes:
            return ""
        return " (score " + ", ".join(partes) + ")"

    def _formatear_fragmentos(self, fragmentos: list[dict]) -> str:
        return "\n\n---\n\n".join(
            f"FUENTE: {self._ubicacion(fragmento)}"
            f"{self._etiqueta_score(fragmento)}\n{fragmento['texto']}"
            for fragmento in fragmentos
        )

    @staticmethod
    def _ubicacion(fragmento: dict) -> str:
        ubicacion = str(fragmento.get("fuente") or "desconocida")
        pagina = fragmento.get("pagina")
        fila = fragmento.get("fila")
        if pagina is not None:
            ubicacion += f", página {pagina}"
        if fila is not None:
            ubicacion += f", fila {fila}"
        return ubicacion

    def _mensaje_sin_evidencia(self, query: str) -> str:
        diagnostico = self._cache_diagnosticos.get((query or "").strip(), {})
        entidades = diagnostico.get("entidades_ausentes") or []
        detalle = ""
        if entidades:
            detalle = (
                " No encontré evidencia sobre: "
                + ", ".join(entidades)
                + "."
            )
        elif diagnostico.get("motivo") == "bajo_umbral":
            detalle = " Los fragmentos recuperados no fueron suficientemente relevantes."
        elif diagnostico.get("error"):
            detalle = f" Error de recuperación: {diagnostico['error']}."
        return (
            "Sin evidencia documental suficiente: no se encontraron fragmentos "
            "relevantes para responder sin inventar." + detalle
        )

    @staticmethod
    def _normalizar_cita(texto: str) -> str:
        normalizado = unicodedata.normalize("NFKC", texto or "").casefold()
        return re.sub(r"\s+", " ", normalizado).strip()

    def _evidencia_por_id(self, cita_id: str) -> dict | None:
        fragmento = self._cache_evidencia.get(cita_id)
        if fragmento is None:
            fragmento = self._almacen.obtener(cita_id)
            if fragmento is not None:
                self._cache_evidencia[cita_id] = fragmento
        return fragmento

    def _crear_herramientas_busqueda(self):
        @tool
        def buscar_normatividad(query: str) -> str:
            """Busca y devuelve evidencia normativa formateada; conserva compatibilidad."""
            fragmentos = self._recuperar(query)
            if not fragmentos:
                return self._mensaje_sin_evidencia(query)
            return self._formatear_fragmentos(fragmentos)

        @tool
        def buscar_evidencia(query: str) -> str:
            """Recupera fragmentos crudos con fuente, página/fila, score y cita_id."""
            fragmentos = self._recuperar(query)
            clave = (query or "").strip()
            diagnostico = self._cache_diagnosticos.get(clave, {})
            return json.dumps(
                {
                    "consulta": query,
                    "total": len(fragmentos),
                    "sin_evidencia": not fragmentos,
                    "fragmentos": fragmentos,
                    "diagnostico": diagnostico,
                    "nota": (
                        "La evidencia es la única fuente válida; usa cita_id y "
                        "verificar_cita antes de afirmar una cita textual. "
                        "Si sin_evidencia es true, no inventes una respuesta."
                    ),
                },
                ensure_ascii=False,
                default=str,
            )

        @tool
        def verificar_cita(cita: str, query: str = "", cita_id: str = "") -> str:
            """Verifica que una cita textual aparezca en la evidencia recuperada.

            Args:
                cita: Texto que se quiere verificar.
                query: Consulta original para recuperar la misma evidencia.
                cita_id: Identificador devuelto por buscar_evidencia.
            """
            consulta_usada = query or "(cache)"
            if cita_id:
                # La verificación no vuelve a consultar el índice: solo puede
                # validar evidencia ya recuperada (en memoria o en el almacén
                # en disco que comparten las llamadas MCP).
                fragmento = self._evidencia_por_id(cita_id)
                if fragmento is None:
                    return json.dumps(
                        {
                            "existe": False,
                            "coincide": False,
                            "consulta_usada": consulta_usada,
                            "cita_id": cita_id,
                            "fragmentos_revisados": 0,
                            "error": "cita_id_no_en_cache",
                            "nota": (
                                "El cita_id no corresponde a evidencia recuperada "
                                "recientemente. Usa buscar_evidencia y verifica "
                                "contra el cita_id devuelto."
                            ),
                        },
                        ensure_ascii=False,
                        default=str,
                    )
                fragmentos = [fragmento]
            elif query and query.strip() in self._cache_consultas:
                # Reutiliza exactamente la recuperación ya hecha por
                # buscar_normatividad o buscar_evidencia.
                fragmentos = self._desde_cache(query.strip())
            elif query:
                fragmentos = self._recuperar(query)
            else:
                fragmentos = []

            buscada = self._normalizar_cita(cita)
            for fragmento in fragmentos:
                if buscada and buscada in self._normalizar_cita(fragmento["texto"]):
                    return json.dumps(
                        {
                            "existe": True,
                            "coincide": True,
                            "consulta_usada": consulta_usada,
                            **fragmento,
                        },
                        ensure_ascii=False,
                        default=str,
                    )

            return json.dumps(
                {
                    "existe": False,
                    "coincide": False,
                    "consulta_usada": consulta_usada,
                    "cita": cita,
                    "fragmentos_revisados": len(fragmentos),
                    "nota": (
                        "La cita no aparece literalmente en la evidencia "
                        "recuperada. Reformula la búsqueda o no la presentes "
                        "como cita textual."
                    ),
                },
                ensure_ascii=False,
                default=str,
            )

        return buscar_normatividad, buscar_evidencia, verificar_cita

    # Interfaz pública

    def procesar(self, consulta: str) -> str:
        """Recupera evidencia y la devuelve con fuentes, sin inventar una síntesis."""
        from queue import Queue, Empty
        from threading import Thread
        import socket

        result = Queue()

        def remote():
            try:
                with socket.create_connection(("api.pinecone.io", 443), timeout=3):
                    pass
                result.put(("pinecone", self._tools[0].invoke({"query": consulta})))
            except Exception as error:
                result.put(("error", type(error).__name__))

        Thread(target=remote, daemon=True).start()
        try:
            mode, evidence = result.get(timeout=12)
        except Empty:
            mode, evidence = "error", "Tiempo de recuperacion remota agotado"

        if (
            mode == "pinecone"
            and evidence
            and not evidence.startswith(("No se encontr", "Sin evidencia"))
        ):
            return "## Evidencia normativa recuperada\n\n" + evidence

        clave = (consulta or "").strip()

        if mode == "pinecone":
            # La búsqueda híbrida ya revisó el corpus local con el mismo
            # filtro: repetirlo solo agregaría latencia.
            diagnostico = self._cache_diagnosticos.get(clave, {})
            if not diagnostico.get("error") and diagnostico.get("lexico") == "ok":
                return self._mensaje_sin_evidencia(consulta)

        # Si Pinecone no dio evidencia, se intenta el corpus local con el
        # mismo filtro híbrido; así una caída remota no inventa una respuesta.
        self._cache_consultas.pop(clave, None)
        self._cache_diagnosticos.pop(clave, None)
        fragmentos = self._recuperar_local(consulta)
        if not fragmentos:
            return self._mensaje_sin_evidencia(consulta)
        return (
            "## Evidencia normativa recuperada\n\n"
            "Respuesta basada en fragmentos literales del corpus local "
            "(Pinecone no disponible o sin evidencia suficiente).\n\n"
            + self._formatear_fragmentos(fragmentos)
        )

    def __repr__(self) -> str:
        return f"<Agente {self.nombre} | modelo: {self.modelo}>"


normatividad_rag_agent = NormatividadRAGAgent()
