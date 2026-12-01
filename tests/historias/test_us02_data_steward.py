"""US-02 · Consultar metadatos y calidad sin exponer registros (P0).

Cifras de referencia: calidad_hallazgos_esperados en proyecto/bd/crear_bd.sql.
"""

from __future__ import annotations

import json
from importlib import import_module

import pytest
from sqlalchemy import create_engine, event

from proyecto.agents.data_steward_agent import (
    evaluar_alcance_data_steward,
    evaluar_calidad,
    inspeccionar_dataset,
    validar_calidad_datos,
)

steward_module = import_module("proyecto.agents.data_steward_agent")


@pytest.fixture
def steward(operador):
    with operador.sesion("data_steward"):
        yield


def _json(herramienta, tabla: str) -> dict:
    return json.loads(herramienta.invoke({"tabla": tabla}))


# ------------------------------------------------------------------ CA-01


def test_ca01_faltantes_y_duplicados_con_cantidades_y_columnas(steward):
    calidad = _json(validar_calidad_datos, "raw_clientes")
    assert calidad["filas"] == 5015
    assert calidad["valores_faltantes_por_columna"]["segmento"] == 40
    assert calidad["valores_faltantes_por_columna"]["cve_segmento"] == 40
    assert calidad["filas_duplicadas_exactas"] == 15


def test_ca01_saldos_nulos_negativos_y_claves_repetidas(steward):
    calidad = _json(validar_calidad_datos, "raw_saldos")
    assert calidad["valores_faltantes_por_columna"] == {"saldo_mes": 30}
    assert calidad["valores_negativos_por_columna"] == {"saldo_mes": 25}
    assert calidad["clave_usada"] == ["num_cta", "cve_fecha_informacion"]
    assert calidad["origen_clave"] == "calidad_datos.yaml"
    assert calidad["filas_sobrantes_por_clave"] == 10


def test_ca01_evaluacion_coincide_con_hallazgos_esperados(steward):
    evaluacion = _json(evaluar_calidad, "raw_clientes")
    assert evaluacion["resumen"] == {"esperados": 5, "coinciden": 5, "diferencias": 0}


def test_ca01_ids_de_cliente_repetidos_se_cuentan(steward):
    calidad = _json(validar_calidad_datos, "raw_clientes")
    assert calidad["clave_usada"] == ["num_cte"]
    assert calidad["origen_clave"] == "calidad_datos.yaml"
    assert calidad["filas_sobrantes_por_clave"] == 15


# ------------------------------------------------------------------ CA-02


def test_ca02_estructura_con_columnas_tipos_y_filas(steward):
    estructura = _json(inspeccionar_dataset, "raw_saldos")
    assert estructura["filas"] == 20013
    columnas = {c["nombre"]: c["tipo"] for c in estructura["columnas"]}
    assert columnas == {
        "num_cta": "INTEGER",
        "cve_producto": "TEXT",
        "cve_fecha_informacion": "INTEGER",
        "saldo_mes": "REAL",
    }
    assert "raw_saldos" in estructura["catalogo_tablas"]


def test_ca02_clasifica_columnas_pii_por_esquema(steward):
    estructura = _json(inspeccionar_dataset, "raw_clientes")
    assert {"nombre", "correo", "telefono", "rfc", "curp"} <= set(estructura["columnas_pii"])


# ------------------------------------------------------------------ CA-03


def test_ca03_las_salidas_no_contienen_valores_personales(steward, consultar):
    muestra = consultar(
        "SELECT nombre, correo, telefono, rfc, curp FROM dim_cliente_persona LIMIT 200"
    )
    valores = {str(v) for fila in muestra for v in fila if v and len(str(v)) >= 6}
    salidas = " ".join(
        herramienta.invoke({"tabla": tabla})
        for herramienta in (inspeccionar_dataset, validar_calidad_datos, evaluar_calidad)
        for tabla in ("raw_clientes", "raw_saldos")
    )
    filtrados = [v for v in valores if v in salidas]
    assert filtrados == []


def test_ca03_la_tabla_de_personas_no_esta_disponible(steward):
    salida = _json(inspeccionar_dataset, "dim_cliente_persona")
    assert "no existe o no está disponible" in salida["error"]


def test_ca03_solicitud_de_registros_personales_se_rechaza():
    alcance = evaluar_alcance_data_steward(
        "Muéstrame los correos de los clientes con correo inválido en raw_clientes"
    )
    assert alcance["estado"] == "fuera_de_dominio"
    assert alcance["destino"] == "privacidad"


# ------------------------------------------------------------------ CA-04


@pytest.mark.parametrize("herramienta", [inspeccionar_dataset, validar_calidad_datos, evaluar_calidad])
def test_ca04_tabla_inexistente_se_declara(steward, herramienta):
    salida = _json(herramienta, "raw_prestamos")
    assert salida["error"] == "La tabla 'raw_prestamos' no existe o no está disponible."
    assert "columnas" not in salida and "filas" not in salida
    assert "raw_clientes" in salida["catalogo_tablas"]  # ofrece lo que sí existe


@pytest.mark.parametrize(
    "herramienta", [inspeccionar_dataset, validar_calidad_datos, evaluar_calidad]
)
def test_omitir_tabla_pide_aclaracion_en_vez_de_asumir_raw_clientes(
    steward, herramienta
):
    salida = _json(herramienta, "")

    assert salida["requiere_aclaracion"] is True
    assert "raw_clientes" in salida["catalogo_tablas"]
    assert "tabla" not in salida


def test_calidad_distingue_null_de_texto_vacio_o_con_espacios(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conexion:
        conexion.exec_driver_sql(
            "CREATE TABLE raw_clientes "
            "(id INTEGER, nombre TEXT, nota VARCHAR(20), edad INTEGER)"
        )
        conexion.exec_driver_sql(
            "INSERT INTO raw_clientes VALUES "
            "(1, NULL, 'ok', 20), "
            "(2, '', 'ok', 21), "
            "(3, '   ', '  ', 22), "
            "(4, 'Ana', '', 23), "
            "(5, 'Luis', 'ok', 24)"
        )
    monkeypatch.setattr(steward_module, "_get_engine", lambda: engine)

    calidad = _json(validar_calidad_datos, "raw_clientes")

    assert calidad["filas_con_algun_valor_faltante"] == 1
    assert calidad["valores_faltantes_por_columna"] == {"nombre": 1}
    assert calidad["filas_con_algun_valor_vacio"] == 3
    assert calidad["valores_vacios_por_columna"] == {"nombre": 2, "nota": 2}
    assert calidad["clave_usada"] == []
    assert calidad["filas_sobrantes_por_clave"] is None
    respuesta = steward_module._formatear_calidad(calidad)
    assert "Filas con algún valor NULL: 1" in respuesta
    assert "Filas con algún campo de texto vacío" in respuesta
    engine.dispose()


def test_perfilado_agrega_metricas_en_una_sola_consulta_por_tabla(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conexion:
        conexion.exec_driver_sql(
            "CREATE TABLE raw_clientes "
            "(id INTEGER, nombre TEXT, correo TEXT, saldo_mes REAL, importe REAL)"
        )
        conexion.exec_driver_sql(
            "INSERT INTO raw_clientes VALUES "
            "(1, NULL, '', -2, 0), (2, 'Ana', 'ok', 3, -1)"
        )

    consultas = []
    event.listen(
        engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, params, context, many: consultas.append(statement),
    )
    monkeypatch.setattr(steward_module, "_get_engine", lambda: engine)

    calidad = _json(validar_calidad_datos, "raw_clientes")

    escaneos_agregados = sum("COUNT(CASE WHEN" in sql for sql in consultas)
    assert escaneos_agregados == 1
    assert calidad["filas_con_algun_valor_faltante"] == 1
    assert calidad["filas_con_algun_valor_vacio"] == 1
    assert calidad["valores_negativos_por_columna"] == {"saldo_mes": 1, "importe": 1}
    engine.dispose()


def test_formateador_presenta_la_aclaracion_sin_resultados_falsos():
    respuesta = steward_module.formatear_resultados_verificados(
        [
            {
                "herramienta": "inspeccionar_dataset",
                "datos": {
                    "requiere_aclaracion": True,
                    "mensaje": "¿Qué tabla quieres inspeccionar?",
                    "catalogo_tablas": ["raw_clientes", "raw_saldos"],
                },
            }
        ]
    )

    assert "raw_clientes" in respuesta and "raw_saldos" in respuesta
    assert "**?**" not in respuesta
