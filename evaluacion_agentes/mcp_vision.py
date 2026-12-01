"""Instrumentación local de transcripción; mismas herramientas y autorización.

Solo el evaluador la inicia con un archivo de salida dentro de su laboratorio.
No modifica los prompts, el modelo ni las respuestas del servidor original.
"""
import json
import importlib
import os
from pathlib import Path
import time


def main():
    agent = importlib.import_module('proyecto.agents.document_intelligence_agent')
    original = agent._vision
    destination = Path(os.environ['EVALUACION_VISION_TRAZA'])
    root = Path(os.environ['PROYECTO_AUTH_DIR']).parent.resolve()
    if destination.resolve().parent != root:
        raise ValueError('La evidencia debe quedar en el laboratorio aislado.')

    def measured(prompt, path, model):
        start = time.perf_counter()
        result = original(prompt, path, model)
        destination.write_text(json.dumps({'model': model, 'text': result,
            'seconds': round(time.perf_counter() - start, 3)}, ensure_ascii=False), encoding='utf-8')
        return result

    agent._vision = measured
    try:
        from proyecto.mcp_servers.document_intelligence_server import mcp
        mcp.run()
    finally:
        agent._vision = original


if __name__ == '__main__':
    main()
