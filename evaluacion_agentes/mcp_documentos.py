"""Instrumentación de fecha solo para evaluación aislada por MCP STDIO.

Reutiliza el servidor y la autorización originales. No añade herramientas,
no cambia argumentos públicos ni acepta una fecha desde un documento.
"""
from datetime import date
from functools import partial
import os


def main():
    from proyecto.agents import document_requirements as requirements
    day = date.fromisoformat(os.environ['EVALUACION_FECHA_DOCUMENTAL'])
    original = requirements.evaluate_requirement_metadata
    requirements.evaluate_requirement_metadata = partial(original, today=day)
    try:
        from proyecto.mcp_servers.document_intelligence_server import mcp
        mcp.run()
    finally:
        requirements.evaluate_requirement_metadata = original


if __name__ == '__main__':
    main()
