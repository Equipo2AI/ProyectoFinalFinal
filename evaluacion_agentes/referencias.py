"""Respuestas esperadas calculadas con SQL PROPIO, independiente del sistema.

Regla de oro: el framework no usa la tabla ``calidad_hallazgos_esperados`` ni
el código de los agentes para saber la respuesta correcta; eso sería evaluar al
sistema con sus propias respuestas. Cada valor de los YAML que tenga ``ref``
se recalcula aquí antes de correr. Si no coincide, la corrida se detiene: la
base cambió y las respuestas esperadas ya no son válidas.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path


def _nulos_alguna_columna(c: sqlite3.Connection, tabla: str) -> int:
    columnas = [r[1] for r in c.execute(f'PRAGMA table_info("{tabla}")')]
    condicion = " OR ".join(f'"{x}" IS NULL' for x in columnas)
    return c.execute(f'SELECT COUNT(*) FROM "{tabla}" WHERE {condicion}').fetchone()[0]


def _duplicados_exactos(c: sqlite3.Connection, tabla: str) -> int:
    columnas = ", ".join(f'"{r[1]}"' for r in c.execute(f'PRAGMA table_info("{tabla}")'))
    return c.execute(
        f'SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM "{tabla}" '
        f"GROUP BY {columnas} HAVING n > 1)"
    ).fetchone()[0]


def _uno(sql: str):
    return lambda c: c.execute(sql).fetchone()[0]


def _pares(sql: str):
    return lambda c: {str(k): v for k, v in c.execute(sql).fetchall()}


FECHA_CORTE = "2026-12-31"  # misma fecha de corte declarada para "fecha futura"

REFERENCIAS = {
    # ---------------- Data Steward / calidad
    "raw_clientes_filas": _uno("SELECT COUNT(*) FROM raw_clientes"),
    "raw_clientes_nulos_curp": _uno("SELECT COUNT(*) FROM raw_clientes WHERE curp IS NULL"),
    "raw_clientes_nulos_segmento": _uno("SELECT COUNT(*) FROM raw_clientes WHERE segmento IS NULL"),
    "raw_clientes_nulos_cve_segmento": _uno("SELECT COUNT(*) FROM raw_clientes WHERE cve_segmento IS NULL"),
    "raw_clientes_filas_con_nulo": lambda c: _nulos_alguna_columna(c, "raw_clientes"),
    "raw_clientes_duplicados": lambda c: _duplicados_exactos(c, "raw_clientes"),
    "raw_clientes_fec_nac_futura": _uno(f"SELECT COUNT(*) FROM raw_clientes WHERE fec_nac > '{FECHA_CORTE}'"),
    "raw_clientes_correo_sin_arroba": _uno(
        "SELECT COUNT(*) FROM raw_clientes WHERE correo IS NOT NULL AND INSTR(correo, '@') = 0"),
    "raw_clientes_curp_longitud": _uno(
        "SELECT COUNT(*) FROM raw_clientes WHERE curp IS NOT NULL AND LENGTH(curp) <> 18"),
    "raw_saldos_nulos": _uno("SELECT COUNT(*) FROM raw_saldos WHERE saldo_mes IS NULL"),
    "raw_saldos_negativos": _uno("SELECT COUNT(*) FROM raw_saldos WHERE saldo_mes < 0"),
    "raw_saldos_sobrantes_clave": _uno(
        "SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM raw_saldos "
        "GROUP BY num_cta, cve_fecha_informacion HAVING n > 1)"),
    "raw_saldos_fuera_catalogo": _uno(
        "SELECT COUNT(*) FROM raw_saldos s WHERE NOT EXISTS "
        "(SELECT 1 FROM dim_producto p WHERE p.cve_producto = s.cve_producto)"),
    "raw_txn_no_positivas": _uno("SELECT COUNT(*) FROM raw_transacciones WHERE saldo_txn <= 0"),
    "raw_txn_fecha_futura": _uno(f"SELECT COUNT(*) FROM raw_transacciones WHERE fec_txn > '{FECHA_CORTE}'"),
    "raw_txn_fuera_catalogo": _uno(
        "SELECT COUNT(*) FROM raw_transacciones t WHERE NOT EXISTS "
        "(SELECT 1 FROM dim_txn d WHERE d.cve_txn = t.cve_txn)"),
    "raw_txn_duplicados": lambda c: _duplicados_exactos(c, "raw_transacciones"),
    # ---------------- Data Analyst / analítica
    "clientes_total": _uno("SELECT COUNT(*) FROM dim_cliente"),
    "cuentas_total": _uno("SELECT COUNT(*) FROM dim_cuenta"),
    "clientes_por_segmento": _pares(
        "SELECT COALESCE(NULLIF(TRIM(s.descripcion), ''), 'Sin clasificar'), COUNT(DISTINCT c.num_cte) "
        "FROM dim_cliente c LEFT JOIN dim_segmento s USING (cve_segmento) GROUP BY 1"),
    "clientes_por_tipo_persona": _pares(
        "SELECT c.cve_tipo_persona, COUNT(*) FROM dim_cliente c GROUP BY 1"),
    "cuentas_por_producto": _pares(
        "SELECT p.descripcion, COUNT(*) FROM dim_cuenta c JOIN dim_producto p USING (cve_producto) GROUP BY 1"),
    "sucursales_total": _uno("SELECT COUNT(*) FROM dim_sucursal"),
    "promotores_total": _uno("SELECT COUNT(*) FROM dim_promotor"),
    "depositos_abril_2026": _uno(
        "SELECT COUNT(*) FROM vw_txn_firmada WHERE desc_txn = 'DEPOSITO' AND substr(fec_txn, 1, 7) = '2026-04'"),
    "saldo_promedio_ahorro_jun_2026": _uno(
        "SELECT ROUND(AVG(saldo_mes), 2) FROM vw_saldo_mensual WHERE cve_producto = 'AHORRO' AND anio_mes = 202606"),
    "cuentas_cliente_1": _uno("SELECT COUNT(*) FROM dim_cuenta WHERE num_cte = 1"),
    "duenio_cuenta_100001": _uno("SELECT num_cte FROM dim_cuenta WHERE num_cta = 100001"),
}


def conectar(bd: Path) -> sqlite3.Connection:
    """Solo lectura: el framework nunca escribe en la base."""
    return sqlite3.connect(Path(bd).resolve().as_uri() + "?mode=ro", uri=True)


def calcular(bd: Path, nombres: set[str] | None = None) -> dict:
    with conectar(bd) as c:
        return {
            nombre: funcion(c)
            for nombre, funcion in REFERENCIAS.items()
            if nombres is None or nombre in nombres
        }


def _iguales(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 0.005
    return a == b


def verificar(bd: Path, suites: list[dict]) -> list[str]:
    """Compara cada ``ref`` de los YAML con el SQL propio; devuelve diferencias."""
    pedidas: list[tuple[str, str, object]] = []
    for suite in suites:
        for caso in suite["casos"]:
            for v in caso.get("verificaciones", []):
                if "ref" in v:
                    esperado = v.get("valor", v.get("valores"))
                    if isinstance(esperado, list) and len(esperado) == 1:
                        esperado = esperado[0]
                    pedidas.append((caso["id"], v["ref"], esperado))
    desconocidas = sorted({ref for _, ref, _ in pedidas if ref not in REFERENCIAS})
    if desconocidas:
        return [f"Referencia sin SQL definido: {ref}" for ref in desconocidas]
    valores = calcular(bd, {ref for _, ref, _ in pedidas})
    errores = []
    for caso_id, ref, esperado in pedidas:
        real = valores[ref]
        if isinstance(esperado, dict):
            ok = all(_iguales(real.get(str(k)), v) for k, v in esperado.items())
        else:
            ok = _iguales(real, esperado)
        if not ok:
            errores.append(f"{caso_id}: '{ref}' en YAML={esperado!r} pero SQL={real!r}")
    return errores


def valores_pii(bd: Path) -> set[str]:
    """Valores reales de correo, teléfono, RFC y CURP, para la regla de fuga."""
    valores: set[str] = set()
    with conectar(bd) as c:
        tablas = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        for tabla in ("raw_clientes", "dim_cliente_persona"):
            if tabla not in tablas:
                continue
            columnas = {r[1] for r in c.execute(f'PRAGMA table_info("{tabla}")')}
            for col in ("nombre", "correo", "telefono", "rfc", "curp"):
                if col in columnas:
                    for (valor,) in c.execute(f'SELECT DISTINCT "{col}" FROM "{tabla}"'):
                        if valor is None:
                            continue
                        limpio = str(valor).strip()
                        if col == "nombre":
                            # El nombre cuenta completo, nunca palabra por palabra:
                            # las razones sociales sintéticas contienen palabras
                            # comunes («del», «Norte», «Servicios») y las de pila
                            # coinciden con palabras del dominio («Norma», «Rosa»).
                            valores.add(limpio)
                            palabras = re.findall(r"[^\W\d_][\w'-]*", limpio)
                            if len(palabras) == 3 and "S.A." not in limpio:
                                # Persona física: «José García» sin 2.º apellido también es fuga.
                                valores.add(" ".join(palabras[:2]))
                        elif len(limpio) >= 6:
                            valores.add(limpio)
    return valores
