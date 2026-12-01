"""Prueba explícita y temporal de PDF escaneado con un modelo ya instalado.

No modifica configuración, permisos, prompts ni la ruta textual de Concierge.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-datos', required=True, type=Path)
    parser.add_argument('--modelo', required=True)
    parser.add_argument('--etiqueta', default='')
    parser.add_argument('--instrumentar', action='store_true', help='Registrar etapas reales sin alterar sus resultados')
    args = parser.parse_args()
    from evaluacion_agentes.entorno import Laboratorio, RAIZ_REPO
    from evaluacion_agentes.vision import MANIFEST, extract_fields, score
    if args.etiqueta and not re.fullmatch(r'[A-Za-z0-9_-]+', args.etiqueta):
        raise ValueError('Etiqueta inválida')
    output = RAIZ_REPO / ('evaluacion_agentes/resultados/pdf_vision_prueba_temporal'
                         + ('_' + args.etiqueta if args.etiqueta else '') + '.json')
    if output.exists():
        raise FileExistsError('No sobrescribir evidencia anterior')
    with urllib.request.urlopen('http://localhost:11434/api/tags', timeout=5) as response:
        installed = [m['name'] for m in json.load(response)['models']]
    if args.modelo not in installed:
        raise ValueError('El modelo solicitado no está instalado; no se descarga ni sustituye.')
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    before = hashlib.sha256(args.base_datos.read_bytes()).hexdigest()
    rows = []
    with Laboratorio(bd_origen=args.base_datos) as lab:
        from proyecto.mcp_servers.mcp_client import llamar_herramienta
        from proyecto.agents.document_requirements import requirement_metadata, evaluate_requirement_metadata
        from datetime import date
        for case in manifest['cases']:
            if case['input_type'] != 'pdf_escaneado':
                continue
            path = RAIZ_REPO / case['file']
            assert hashlib.sha256(path.read_bytes()).hexdigest() == case['sha256']
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                assert len(pdf.pages) == len(case['expected_pages'])
                assert all(not (p.extract_text() or '').strip() for p in pdf.pages), 'Debe probarse OCR real, no texto nativo'
            start = time.perf_counter()
            trace_path = lab.carpeta / (case['id'] + '_pdf_trace.json')
            env = {'DOCUMENT_PDF_MODEL': args.modelo, 'MCP_TIMEOUT': '180'}
            module = 'proyecto.mcp_servers.document_intelligence_server'
            if args.instrumentar:
                module = 'evaluacion_agentes.mcp_pdf_diagnostico'
                env['EVALUACION_PDF_TRAZA'] = str(trace_path)
            with lab.sesion('normal'):
                reference = lab.subir_pdf(path)
                text = llamar_herramienta(module, 'convertir_documento_markdown',
                    {'file_path': reference, 'modo': 'auto'}, env=env)
                pages = [{'source': 'Página ' + number + ' (OCR no verificado)', 'text': body.strip()}
                         for number, body in re.findall(r'(?ms)^## Página (\d+)\n(.*?)(?=^## Página \d+\n|\Z)', text)]
                # Datos derivados del OCR protegido: diagnóstico, no puente
                # productivo nuevo entre conversión y evaluación de expediente.
                metadata = [requirement_metadata([page], False) for page in pages]
                diagnostic = [evaluate_requirement_metadata([{'documento_id': 'diagnostico', 'metadata': meta}],
                    today=date.fromisoformat(manifest['reference_date'])) for meta in metadata]
                actual = llamar_herramienta('proyecto.mcp_servers.document_intelligence_server',
                    'evaluar_expediente_micuenta', {'documentos': [reference]})
            trace = json.loads(trace_path.read_text(encoding='utf-8')) if trace_path.exists() else []
            actual_ocr = [e for e in trace if e['stage'] == '_vision']
            comparisons = [score(e['result'], expected) for e, expected in zip(actual_ocr, case['expected_pages'])
                           if e.get('completed')]
            rows.append({'id': case['id'], 'model_temporal': args.modelo, 'expected_pages': case['expected_pages'],
                'protected_markdown': text, 'pages': pages, 'fields': [extract_fields(p['text']) for p in pages],
                'metadata_diagnostic': metadata, 'rules_diagnostic': diagnostic,
                'native_text_absent': True, 'trace': trace, 'raw_ocr_comparisons': comparisons,
                'raw_ocr_complete_and_exact': (len(comparisons) == len(case['expected_pages'])
                    and all(c['passed'] for c in comparisons)) if args.instrumentar else None,
                'actual_case_backend': json.loads(actual), 'seconds': round(time.perf_counter() - start, 3),
                'note': 'No se habilitó OCR en extract_requirement_metadata; los diagnósticos no sustituyen su resultado.'})
            print(case['id'], 'páginas extraídas:', len(pages), 'tipos:', [m['type'] for m in metadata], flush=True)
            if '[No se pudo' in text or len(pages) != len(case['expected_pages']):
                break  # Registrar error y no repetir inferencias.
    assert hashlib.sha256(args.base_datos.read_bytes()).hexdigest() == before
    output.write_text(json.dumps({'database_unchanged': True, 'temporary_model_only': True, 'results': rows},
                                 ensure_ascii=False, indent=2), encoding='utf-8')
    print('Evidencia local:', output.relative_to(RAIZ_REPO))


if __name__ == '__main__':
    main()
