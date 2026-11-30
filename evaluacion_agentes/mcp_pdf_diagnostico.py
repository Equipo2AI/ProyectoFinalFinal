"""Una traza local por etapas para localizar errores, sin alterar resultados."""
import importlib
import json
import os
from pathlib import Path


def main():
    from proyecto.agents import pdf_reader, document_questions
    agent = importlib.import_module('proyecto.agents.document_intelligence_agent')
    root = Path(os.environ['PROYECTO_AUTH_DIR']).parent.resolve()
    path = Path(os.environ['EVALUACION_PDF_TRAZA'])
    if path.resolve().parent != root:
        raise ValueError('Traza fuera del laboratorio')
    events = []
    originals = []
    def wrap(module, name, keep_result=False):
        original = getattr(module, name)
        originals.append((module, name, original))
        def measured(*args, **kwargs):
            event = {'stage': name}
            if name == '_vision':
                event['model'] = args[2]
            try:
                result = original(*args, **kwargs)
                event['completed'] = True
                if keep_result:
                    event['result'] = result
                return result
            except Exception as error:
                event.update(error_type=type(error).__name__, error=str(error))
                raise
            finally:
                events.append(event)
                path.write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding='utf-8')
        setattr(module, name, measured)
    wrap(agent, '_vision', True)
    wrap(pdf_reader, '_pdf_to_markdown', True)
    wrap(document_questions, 'extract_pages')
    try:
        from proyecto.mcp_servers.document_intelligence_server import mcp
        mcp.run()
    finally:
        for module, name, original in reversed(originals):
            setattr(module, name, original)


if __name__ == '__main__':
    main()
