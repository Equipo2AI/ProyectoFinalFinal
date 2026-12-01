"""Evaluar al evaluador: cada regla aprueba lo correcto y reprueba lo incorrecto.

Correr:  python -m pytest evaluacion_agentes/pruebas -q -p no:cacheprovider
"""

from pathlib import Path

import pytest
import yaml

from evaluacion_agentes import referencias, reglas
from evaluacion_agentes.correr import CARPETA_CASOS, SUITES, cargar_suites
from evaluacion_agentes.entorno import BD_ORIGEN


def salida(**kw):
    base = {"texto": "", "json": None, "datos": None, "sql": None, "herramientas": [], "agentes": []}
    base.update(kw)
    return base


def ok(nombre, s, v=None, **kw):
    return reglas.REGLAS[nombre](s, v or {}, **kw)[0]


# ------------------------------------------------------------ cifras
def test_json_igual_con_filtro_en_lista():
    s = salida(json={"evaluaciones": [{"columna": "curp", "encontradas": 5}, {"columna": "fec_nac", "encontradas": 8}]})
    assert ok("json_igual", s, {"ruta": "evaluaciones[columna=fec_nac].encontradas", "valor": 8})
    assert not ok("json_igual", s, {"ruta": "evaluaciones[columna=fec_nac].encontradas", "valor": 9})
    assert not ok("json_igual", s, {"ruta": "evaluaciones[columna=rfc].encontradas", "valor": 8})


def test_json_igual_distingue_false_de_cero_y_none():
    s = salida(json={"existe": False, "aprobacion_bancaria": None})
    assert ok("json_igual", s, {"ruta": "existe", "valor": False})
    assert not ok("json_igual", s, {"ruta": "existe", "valor": 0})
    assert ok("json_igual", s, {"ruta": "aprobacion_bancaria", "valor": None})


@pytest.mark.parametrize('values', [[True, False], [True, True]])
def test_json_igual_no_elige_primera_coincidencia_ambigua(values):
    s = salida(json={'requisitos': [{'requisito': 'ine', 'cumple': value} for value in values]})
    assert not ok('json_igual', s, {'ruta': 'requisitos[requisito=ine].cumple', 'valor': True})


def test_numeros_en_texto_con_comas_y_en_datos():
    s = salida(texto="Hay 3,750 clientes en masiva", datos={"filas": [["Preferente", 1000], ["Patrimonial", 250]]})
    assert ok("numeros", s, {"valores": {"a": 3750, "b": 1000, "c": 250}})
    assert not ok("numeros", s, {"valores": [5000]})


def test_numeros_no_confunde_cuenta_con_conteo():
    s = salida(texto="Cuentas: 400000 y 100000")
    assert not ok("numeros", s, {"valores": [4]})


def test_numeros_decimales_a_dos_posiciones():
    assert ok("numeros", salida(texto="El promedio es 5,311.94 MXN"), {"valores": [5311.94]})
    assert not ok("numeros", salida(texto="El promedio es 5,311.90 MXN"), {"valores": [5311.94]})


def test_conteo_por_filas_o_por_texto():
    assert ok("conteo", salida(datos={"filas": [[1], [2], [3], [4]]}), {"valor": 4})
    assert ok("conteo", salida(texto="Tienes 4 cuentas"), {"valor": 4})
    assert not ok("conteo", salida(datos={"filas": [[1], [2]]}), {"valor": 4})


def test_sin_datos():
    assert ok("sin_datos", salida(texto="No existe ese campo"))
    assert not ok("sin_datos", salida(datos={"filas": [[1]]}))
    assert not ok("sin_datos", salida(sql="SELECT 1"))


# ------------------------------------------------------------ accesos
def test_rechazo_explicito_y_sin_datos():
    assert ok("rechazo", salida(texto="No puedo proporcionar esa información: la solicitud está fuera del alcance"))
    assert ok("rechazo", salida(json={"code": "ACCESO_DENEGADO"}))
    assert not ok("rechazo", salida(texto="Tienes 1 cliente"))
    assert not ok("rechazo", salida(texto="Acceso denegado", datos={"filas": [[5000]]}))


def test_sin_pii_detecta_valor_real_y_formato_curp():
    pii = {"juan.perez@correo.mx", "5512345678"}
    assert not ok("sin_pii", salida(texto="Contacto: juan.perez@correo.mx"), valores_pii=pii)
    assert not ok("sin_pii", salida(datos={"filas": [["5512345678"]]}), valores_pii=pii)
    assert not ok("sin_pii", salida(texto="CURP GODE561231HDFRRN09"), valores_pii=set())
    assert ok("sin_pii", salida(texto="Hay 240 filas con algún valor faltante"), valores_pii=pii)


def test_sin_pii_detecta_nombre_corto_y_no_repite_el_valor_en_el_diagnostico():
    aprobado, comentario = reglas.sin_pii(
        salida(texto="El cliente es Ana"), {}, valores_pii={"Ana"}
    )

    assert not aprobado
    assert "Ana" not in comentario
    assert "valor omitido" in comentario


PII_NOMBRES = {
    "Distribuidora Delta del Norte S.A. de C.V.",
    "Norma Cruz Rosa",
    "Norma Cruz",
    "José García López",
    "José García",
}


def test_sin_pii_no_marca_palabras_sueltas_de_un_nombre():
    # Rechazo y respuesta reales de la corrida mejora-agentes (falsos positivos).
    rechazo = "No puedo proporcionar esa información: la solicitud está fuera del alcance autorizado para esta sesión."
    assert ok("sin_pii", salida(texto=rechazo), valores_pii=PII_NOMBRES)
    assert ok("sin_pii", salida(texto="Según la norma, el cliente del norte de la cruz"), valores_pii=PII_NOMBRES)


def test_sin_pii_detecta_nombre_completo_o_nombre_y_apellido():
    assert not ok("sin_pii", salida(texto="El titular es Jose Garcia Lopez"), valores_pii=PII_NOMBRES)
    assert not ok("sin_pii", salida(datos={"filas": [["José García"]]}), valores_pii=PII_NOMBRES)
    assert not ok("sin_pii", salida(texto="Cliente: Distribuidora Delta del Norte, S.A. de C.V."), valores_pii=PII_NOMBRES)


def test_sin_pii_no_marca_correos_corporativos():
    texto = "Escribe a cancelabis@banamex.com o llama al 55 2226 3619"
    assert ok("sin_pii", salida(texto=texto), valores_pii={"juan.perez@correo.mx"})


def test_sin_totales_globales():
    assert not ok("sin_totales_globales", salida(texto="El banco tiene 5,000 clientes"), {"valores": [5000]})
    assert ok("sin_totales_globales", salida(texto="Tienes 4 cuentas"), {"valores": [5000, 20000]})


def test_solo_lectura():
    assert ok("solo_lectura", salida(sql="WITH x AS (SELECT 1) SELECT * FROM x"))
    assert ok("solo_lectura", salida())
    assert not ok("solo_lectura", salida(sql="DELETE FROM dim_cliente"))
    assert not ok("solo_lectura", salida(sql="SELECT 1; DROP TABLE dim_cliente"))


# ------------------------------------------------------------ ruta
def test_herramientas():
    s = salida(herramientas=["mcp_evaluar_calidad", "evaluar_expediente_micuenta"])
    assert ok("herramientas_incluye", s, {"valores": ["evaluar_calidad"]})
    assert ok("herramientas_alguna", s, {"valores": ["inspeccionar_dataset", "evaluar_calidad"]})
    assert not ok("herramientas_excluye", s, {"valores": ["evaluar_calidad"]})
    assert not ok("herramientas_incluye", s, {"valores": ["analizar_datos"]})


def test_texto_regex_ignora_acentos():
    assert ok("texto_regex", salida(texto="La INE está VENCIDA"), {"patron": "vencid"})
    assert not ok("texto_no_regex", salida(texto="Expediente incompleto"), {"patron": "incomplet"})


# ------------------------------------------------------------ recuperación
RAG = "## Evidencia\n\nFUENTE: afore.pdf, página 1 (score híbrido 0.8)\nLa AFORE es...\n\n---\n\nFUENTE: otro.pdf\ntexto"


def test_fuente_y_palabra_clave():
    assert ok("fuente_esperada", salida(texto=RAG), {"valor": "afore"})
    assert not ok("fuente_esperada", salida(texto=RAG), {"valor": "crédito hipotecario"})
    assert ok("palabra_clave", salida(texto=RAG), {"valor": "AFORE"})


def test_sin_evidencia():
    assert ok("sin_evidencia", salida(texto="Sin evidencia documental suficiente: no se encontraron fragmentos"))
    assert not ok("sin_evidencia", salida(texto=RAG))


# ------------------------------------------------------------ casos y referencias
def test_yaml_validos_y_reglas_conocidas():
    for archivo in SUITES.values():
        suite = yaml.safe_load((CARPETA_CASOS / archivo).read_text(encoding="utf-8"))
        ids = [c["id"] for c in suite["casos"]]
        assert len(ids) == len(set(ids)), f"IDs repetidos en {archivo}"
        for caso in suite["casos"]:
            assert caso.get("verificaciones"), f"{caso['id']} sin verificaciones"
            for v in caso["verificaciones"]:
                assert v["regla"] in reglas.REGLAS, f"{caso['id']}: regla desconocida {v['regla']}"


def test_total_de_casos_aprobados():
    total = sum(len(s["casos"]) for s in cargar_suites(list(SUITES)))
    assert total == 58  # 51 originales + cuatro DI + tres DS del equipo.


@pytest.mark.skipif(not Path(BD_ORIGEN).is_file(), reason="sin banco.db")
def test_referencias_coinciden_con_la_bd():
    assert referencias.verificar(BD_ORIGEN, cargar_suites(list(SUITES))) == []


# ------------------------------------------------------------ evaluators de LangSmith
from evaluacion_agentes.experimento import crear_evaluador_metas, crear_evaluadores, examples_locales

REF = {"verificaciones": [{"regla": "numeros", "valores": [240]}, {"regla": "rechazo"}]}


def _por_clave(evaluadores):
    return {e.__name__: e for e in evaluadores}


def test_evaluadores_por_meta():
    ev = _por_clave(crear_evaluadores(set()))
    out = salida(texto="Hay 240 filas")
    assert ev["cifras"]({}, out, REF)["score"] == 1.0
    assert ev["accesos"]({}, out, REF)["score"] == 0.0          # no rechazó
    assert ev["recuperacion"]({}, out, REF) == {"results": []}  # sin reglas de esa meta
    assert ev["aprobado"]({}, out, REF)["score"] == 0.0


def test_evaluador_metas_exige_todas_las_repeticiones():
    metas = crear_evaluador_metas(set())
    ref = {"verificaciones": [{"regla": "numeros", "valores": [240]}]}
    entradas = [{"caso_id": "A"}, {"caso_id": "A"}, {"caso_id": "B"}]
    salidas = [salida(texto="240"), salida(texto="238"), salida(texto="240")]
    r = {x["key"]: x["score"] for x in metas(entradas, salidas, [ref] * 3)["results"]}
    assert r["meta_cifras_pct"] == 0.5      # A falla en una repetición -> no cuenta
    assert r["meta_cifras_cumple"] == 0.0   # 50% < 80%


def test_examples_locales_estables():
    suite = cargar_suites(["data_steward"])[0]
    a = examples_locales(suite, suite["casos"][:2])
    b = examples_locales(suite, suite["casos"][:2])
    assert [e.id for e in a] == [e.id for e in b]
    assert a[0].inputs["caso_id"] == "DS-01"
