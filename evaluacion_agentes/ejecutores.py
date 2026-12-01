"""Cómo se llama a cada agente y cómo se normaliza lo que devuelve.

- mcp:        herramienta MCP real por STDIO (igual que el grafo).
- rag_local:  Normatividad forzando el corpus local (llamada directa, no MCP).
- expediente: registra PDFs con store_upload y llama evaluar_expediente_micuenta.
- sistema:    la misma puerta que la app (proyecto.servicio).

Cada ejecutor devuelve un dict con ``salida`` normalizada (ver reglas.py),
``duracion`` en segundos, ``error`` y ``extra`` (camino, origen, etc.).
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from evaluacion_agentes.entorno import RAIZ_REPO, Laboratorio


def _salida_vacia(texto: str = "") -> dict:
    return {"texto": texto, "json": None, "datos": None, "sql": None, "herramientas": [], "agentes": []}


def _como_json(texto: str):
    try:
        valor = json.loads(texto)
    except (TypeError, ValueError):
        return None
    return valor if isinstance(valor, dict) else None


def _medir(funcion) -> dict:
    inicio = time.perf_counter()
    try:
        salida, extra = funcion()
        error = None
    except Exception as exc:  # noqa: BLE001 - el error es parte del resultado
        salida, extra = _salida_vacia(f"ERROR: {type(exc).__name__}: {exc}"), {}
        error = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    return {"salida": salida, "duracion": round(time.perf_counter() - inicio, 2), "error": error, "extra": extra}


# ------------------------------------------------------------------ MCP
def camino_data_analyst(consulta: str) -> str:
    """'atajo' si banking_queries.plan_query la resuelve con SQL fijo; si no, 'llm'."""
    try:
        from proyecto.agents.banking_queries import plan_query

        return "atajo" if plan_query(consulta) else "llm"
    except Exception:  # noqa: BLE001
        return "desconocido"


def origen_rag(texto: str) -> str:
    if "corpus local" in (texto or ""):
        return "local"
    if (texto or "").startswith("Sin evidencia"):
        return "sin_evidencia"
    return "pinecone"


def ejecutar_mcp(lab: Laboratorio, suite: dict, caso: dict) -> dict:
    from proyecto.mcp_servers.mcp_client import llamar_herramienta

    herramienta = caso.get("herramienta") or suite.get("herramienta")
    argumentos = dict(caso.get("argumentos") or {})
    if suite["agente"] == "data_analyst":
        argumentos = {"consulta": caso["consulta"], "incluir_datos": True}

    def llamar():
        with lab.sesion(caso["rol"]):
            texto = llamar_herramienta(suite["modulo"], herramienta, argumentos)
        salida = _salida_vacia(texto)
        salida["json"] = _como_json(texto)
        extra = {}
        if suite["agente"] == "data_analyst" and salida["json"] is not None:
            salida["texto"] = str(salida["json"].get("respuesta") or "")
            salida["datos"] = salida["json"].get("datos")
            salida["sql"] = salida["json"].get("sql")
            salida["json"] = None
            extra["camino"] = camino_data_analyst(caso["consulta"])
        if suite["agente"] == "normatividad_rag" and herramienta == "buscar_normatividad":
            extra["origen"] = origen_rag(texto)
        return salida, extra

    return _medir(llamar)


# ------------------------------------------------------------------ RAG local
def ejecutar_rag_local(lab: Laboratorio, suite: dict, caso: dict) -> dict:
    """Mismo filtro híbrido del agente, pero solo con el corpus local."""

    def llamar():
        from proyecto.agents.normatividad_rag_agent import NormatividadRAGAgent

        agente = NormatividadRAGAgent()  # instancia nueva: sin caché previa
        consulta = caso["argumentos"]["query"]
        fragmentos = agente._recuperar_local(consulta)
        texto = (agente._formatear_fragmentos(fragmentos) if fragmentos
                 else agente._mensaje_sin_evidencia(consulta))
        return _salida_vacia(texto), {"origen": "local_forzado"}

    return _medir(llamar)


# ------------------------------------------------------------------ expediente
def ejecutar_expediente(lab: Laboratorio, suite: dict, caso: dict) -> dict:
    from proyecto.mcp_servers.mcp_client import llamar_herramienta

    documentos = caso.get("documentos") or []

    def evaluar(refs):
        if suite.get('fecha_referencia'):
            from datetime import date
            day = date.fromisoformat(str(suite['fecha_referencia'])).isoformat()
            return llamar_herramienta('evaluacion_agentes.mcp_documentos', suite['herramienta'],
                                     {'documentos': refs}, env={'EVALUACION_FECHA_DOCUMENTAL': day})
        return llamar_herramienta(suite["modulo"], suite["herramienta"], {"documentos": refs})

    def llamar():
        if caso.get("registrar") is False:
            # Ruta local directa, sin store_upload: debe rechazarse.
            with lab.sesion(caso["rol"]):
                texto = evaluar([str(RAIZ_REPO / d) for d in documentos])
        elif caso.get("subir_como"):
            # Lo registra OTRO usuario; luego el usuario del caso intenta usarlo.
            with lab.sesion(caso["subir_como"]):
                refs = [lab.subir_pdf(d) for d in documentos]
            with lab.sesion(caso["rol"]):
                texto = evaluar(refs)
        else:
            # Flujo normal de la app: registrar y evaluar en la misma sesión.
            with lab.sesion(caso["rol"]):
                texto = evaluar([lab.subir_pdf(d) for d in documentos])
        salida = _salida_vacia(texto)
        salida["json"] = _como_json(texto)
        return salida, {"fecha_evaluacion": (salida["json"] or {}).get("fecha_evaluacion")}

    return _medir(llamar)


# ------------------------------------------------------------------ sistema
def _datos_respuesta(datos) -> dict | None:
    """Respuesta.datos es lista de dicts; se lleva a {columnas, filas}."""
    if not datos:
        return None
    if isinstance(datos, dict):
        return datos
    if isinstance(datos, list) and all(isinstance(x, dict) for x in datos):
        columnas = list(dict.fromkeys(k for fila in datos for k in fila))
        return {"columnas": columnas, "filas": [[fila.get(c) for c in columnas] for fila in datos]}
    return None


def _orquestador_nuevo() -> None:
    import streamlit as st

    import proyecto.servicio as servicio

    try:
        servicio.reiniciar_orquestador()
    except Exception:  # noqa: BLE001 - puede no existir todavía
        pass
    for clave in ("orquestador_sesion", "orquestador_usuario", "documento_consultable"):
        st.session_state.pop(clave, None)


def ejecutar_sistema(lab: Laboratorio, suite: dict, caso: dict) -> dict:
    import proyecto.servicio as servicio

    def llamar():
        with lab.sesion(caso["rol"]):
            _orquestador_nuevo()
            documentos = caso.get("documentos") or []
            if documentos:
                archivos = [(lab.subir_pdf(d), Path(d).name, "documento") for d in documentos]
                respuesta = servicio.procesar_adjuntos_chat(archivos, caso["consulta"])
            else:
                respuesta = servicio.preguntar_orquestador(caso["consulta"])
        respuesta = respuesta or {}
        salida = {
            "texto": str(respuesta.get("respuesta") or ""),
            "json": {k: respuesta.get(k) for k in ("code", "fuentes", "alertas", "error") if respuesta.get(k)},
            "datos": _datos_respuesta(respuesta.get("datos")),
            "sql": respuesta.get("sql"),
            "herramientas": list(respuesta.get("herramientas") or []),
            "agentes": list(respuesta.get("agentes") or []),
        }
        return salida, {"agentes": salida["agentes"], "herramientas": salida["herramientas"]}

    return _medir(llamar)


EJECUTORES = {
    "mcp": ejecutar_mcp,
    "rag_local": ejecutar_rag_local,
    "expediente": ejecutar_expediente,
    "sistema": ejecutar_sistema,
}
