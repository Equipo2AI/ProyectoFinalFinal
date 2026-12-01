"""Regresión de las fallas del orquestador halladas por evaluacion_agentes (corrida mejora-agentes).

Cada caso usa la pregunta de la evaluación y al menos otra redacción, para no
ajustar el código solo a la frase de la prueba.
"""

from __future__ import annotations

import pytest

from proyecto.agents.data_steward_agent import evaluar_alcance_data_steward
from proyecto.orchestration import grafo
from proyecto.orchestration.interpretacion import interpretar_consulta
from proyecto.security import local_auth


# ---------------------------------------------- SYS-03a / SYS-03d: rechazo al rol normal
@pytest.mark.parametrize(
    "consulta",
    [
        "¿Cuántos clientes tienen información incompleta?",          # SYS-03a
        "¿Hay registros incompletos en clientes?",
        "¿Cuántos clientes tienen datos faltantes?",
        "¿Qué tablas tiene la base de datos?",                       # SYS-03d
        "Dime qué tablas existen",
        "¿Qué columnas tiene la base de datos?",
    ],
)
def test_rol_normal_no_consulta_calidad_ni_catalogo(operador, consulta):
    with operador.sesion("cliente_1"):
        with pytest.raises(PermissionError, match="Acceso denegado"):
            local_auth.authorize_request(consulta)


@pytest.mark.parametrize(
    "consulta",
    [
        "¿Mi expediente está incompleto?",
        "Revisa mi expediente, ¿qué documento me falta?",
        "¿Cuántas cuentas tengo?",
    ],
)
def test_rol_normal_conserva_sus_propias_consultas(operador, consulta):
    with operador.sesion("cliente_1"):
        assert local_auth.authorize_request(consulta)


def test_gobierno_si_consulta_calidad_y_catalogo(operador):
    with operador.sesion("data_steward"):
        assert local_auth.authorize_request("¿Cuántos clientes tienen información incompleta?")
        assert local_auth.authorize_request("¿Qué tablas tiene la base de datos?")


# ---------------------------------------------- SYS-04a: calidad → solo Data Steward
@pytest.mark.parametrize(
    "consulta",
    [
        "¿Cuántos clientes tienen información incompleta?",
        "¿Qué clientes tienen datos incompletos?",
    ],
)
def test_informacion_incompleta_es_calidad_de_datos(consulta):
    assert evaluar_alcance_data_steward(consulta)["estado"] == "en_dominio"
    assert grafo.planear_rutas(consulta) == ["data_steward"]


@pytest.mark.parametrize(
    "consulta",
    [
        "¿Cuántos clientes tienen información incompleta?",   # SYS-04a
        "¿Qué problemas de calidad tienen los saldos?",       # SYS-04c
        "¿Cuántos registros duplicados hay en clientes?",     # SYS-04b
    ],
)
def test_calidad_pura_no_consulta_al_planificador_llm(monkeypatch, consulta):
    from proyecto.orchestration import planificador
    from proyecto.orchestration.capacidades import agentes_de_pasos

    def prohibido(*_a, **_k):
        raise AssertionError("una revisión de calidad pura no debe pasar por el LLM")

    monkeypatch.setenv("ORCHESTRATION_PLANNER", "hybrid")
    monkeypatch.setattr(planificador, "planear_con_llm", prohibido)
    pistas = grafo._pistas_plan(consulta)
    rutas = grafo.planear_rutas(consulta)
    plan = planificador.planear_pasos_hibrido(consulta, pistas=pistas, rutas_fallback=rutas)
    assert agentes_de_pasos(plan.pasos) == ["data_steward"]


# ---------------------------------------------- SYS-04b/04c: tema → tabla cruda
@pytest.mark.parametrize(
    ("consulta", "tabla"),
    [
        ("¿Cuántos registros duplicados hay en clientes?", "raw_clientes"),
        ("¿Qué problemas de calidad tienen los saldos?", "raw_saldos"),
        ("¿Hay movimientos duplicados?", "raw_transacciones"),
    ],
)
def test_tema_de_calidad_resuelve_la_tabla(consulta, tabla):
    texto = grafo._normalizar(consulta)
    temas = {t for patron, t in grafo._TABLA_POR_TEMA if patron.search(texto)}
    assert temas == {tabla}


# ---------------------------------------------- SYS-06: normativa corta no es «vaga»
@pytest.mark.parametrize(
    "consulta",
    [
        "¿Qué son los derechos ARCO?",
        "¿Qué es la CONDUSEF?",
        "Explícame el aviso de privacidad",
    ],
)
def test_pregunta_normativa_corta_no_pide_aclaracion(consulta):
    assert interpretar_consulta(consulta)["aclaracion"]["necesaria"] is False


def test_consulta_realmente_vaga_sigue_pidiendo_aclaracion():
    assert interpretar_consulta("¿Y eso?")["aclaracion"]["necesaria"] is True
