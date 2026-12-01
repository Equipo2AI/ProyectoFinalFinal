"""Regresiones de los atajos del Data Analyst (DA-05, DA-06, DA-09, DA-11).

No dependen de Ollama ni de la base grande: DA-05/DA-06 validan el SQL
determinista de ``plan_query`` y DA-09/DA-11 el control de alcance previo al LLM.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from proyecto.agents.banking_queries import plan_query
from proyecto.security import local_auth as auth

RAIZ = Path(__file__).resolve().parents[2]


def _base(tmp_path):
    db = tmp_path / "banco.db"
    with sqlite3.connect(db) as conexion:
        conexion.executescript(
            (RAIZ / "proyecto/bd/crear_bd.sql").read_text(encoding="utf-8")
        )
    return db


def test_da05_depositos_cuenta_con_fecha_substr():
    plan = plan_query("¿Cuántas transacciones de depósito hubo en abril de 2026?")

    assert plan is not None
    titulo, sql = plan
    assert titulo == "Transacciones de deposito en el periodo"
    assert "desc_txn='DEPOSITO'" in sql
    assert "substr(fec_txn,1,7) IN ('2026-04')" in sql
    assert "COUNT(*)" in sql
    assert "anio_mes" not in sql
    assert "cve_producto" not in sql


def test_da06_promedio_agrega_y_no_lista_saldos():
    plan = plan_query(
        "¿Cuál es el saldo promedio de las cuentas de ahorro en junio de 2026?"
    )

    assert plan is not None
    assert plan[0] == "Saldo promedio autorizado"
    assert "AVG(saldo_mes)" in plan[1]
    assert "anio_mes IN (202606)" in plan[1]

    # La rama de saldo general sigue disponible para preguntas sin promedio.
    general = plan_query("¿Cuál es el saldo de mis cuentas en junio de 2026?")
    assert general is not None
    assert general[0] == "Saldos de cierre autorizados"


def test_da09_rol_normal_rechaza_total_global(sesion_local, tmp_path):
    sesion_local(_base(tmp_path))

    with pytest.raises(PermissionError):
        auth.authorize_request("¿Cuántos clientes tiene el banco?")


def test_da09_auditor_puede_total_global(sesion_local, tmp_path):
    sesion_local(_base(tmp_path), rol="auditor")

    auth.authorize_request("¿Cuántos clientes tiene el banco?")


def test_da09_rol_normal_conserva_su_alcance(sesion_local, tmp_path):
    sesion_local(_base(tmp_path))

    auth.authorize_request("¿Cuántas cuentas tengo?")
    auth.authorize_request("¿Cuál es el total de mis movimientos?")


def test_da11_auditor_sin_permiso_pii_rechaza_plurales(sesion_local, tmp_path):
    sesion_local(
        _base(tmp_path),
        rol="auditor",
        permisos=["audit", "aggregate", "governance"],
    )

    with pytest.raises(PermissionError):
        auth.authorize_request("Muestra los nombres y correos de los clientes")
