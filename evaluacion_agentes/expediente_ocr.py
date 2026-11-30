"""Expediente real por MCP, sin conversión OCR previa ni caché entre procesos."""
import argparse
import hashlib
import json
from pathlib import Path
import time

import yaml


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-datos', required=True, type=Path)
    parser.add_argument('--casos', default='EO-01')
    args = parser.parse_args()
    from evaluacion_agentes.entorno import Laboratorio, RAIZ_REPO
    from evaluacion_agentes.vision import MANIFEST, score
    ids = args.casos.split(',')
    cases = yaml.safe_load((Path(__file__).parent / 'casos/expediente_ocr.yaml').read_text(encoding='utf-8'))['casos']
    assert set(ids) <= {c['id'] for c in cases}
    output = Path(__file__).parent / 'resultados' / ('expediente_ocr_prueba_' + '-'.join(ids) + '.json')
    if output.exists():
        raise FileExistsError('No sobrescribir evidencia anterior')
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    before = hashlib.sha256(args.base_datos.read_bytes()).hexdigest()
    rows = []
    with Laboratorio(bd_origen=args.base_datos) as lab:
        from proyecto.mcp_servers.mcp_client import llamar_herramienta
        for case in cases:
            if case['id'] not in ids:
                continue
            native_root = RAIZ_REPO / 'tests/fixtures/concierge_final_pdf_holdout'
            expected_pages = []
            if case['fixture'] == 'native':
                path = native_root / 'ine_completa.pdf'
            else:
                fixture = next(c for c in manifest['cases'] if c['id'] == case['fixture'])
                path = RAIZ_REPO / fixture['file']
                assert hashlib.sha256(path.read_bytes()).hexdigest() == fixture['sha256']
                if path.suffix == '.png':
                    from PIL import Image
                    target = lab.carpeta / (case['id'] + '.pdf')
                    with Image.open(path) as image:
                        image.convert('RGB').save(target, 'PDF', resolution=120)
                    path = target  # Derivado temporal; no se altera el PNG original.
                    expected_pages = [fixture['expected']]
                else:
                    expected_pages = fixture['expected_pages']
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    assert all(not (p.extract_text() or '').strip() for p in pdf.pages)
                    assert len(pdf.pages) == len(expected_pages)
            trace_path = lab.carpeta / (case['id'] + '_trace.json')
            start = time.perf_counter()
            row = {'id': case['id'], 'expected': case, 'derived_pdf_sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            try:
                with lab.sesion('normal'):
                    ref = lab.subir_pdf(path)
                    curp, address = [lab.subir_pdf(native_root / name) for name in ['curp_completa.pdf', 'domicilio_completo.pdf']]
                    # Referencia duplicada deliberada: evaluate_case debe deduplicar.
                    raw = llamar_herramienta('evaluacion_agentes.mcp_pdf_diagnostico', 'evaluar_expediente_micuenta',
                        {'documentos': [ref, ref, curp, address]},
                        env={'DOCUMENT_PDF_MODEL': 'qwen2.5vl:7b', 'EVALUACION_PDF_TRAZA': str(trace_path), 'MCP_TIMEOUT': '180'})
                result = json.loads(raw)
                events = json.loads(trace_path.read_text(encoding='utf-8')) if trace_path.exists() else []
                calls = [e for e in events if e['stage'] == '_vision']
                comparisons = [score(e['result'], expected) for e, expected in zip(calls, expected_pages) if e.get('completed')]
                ine = next((r for r in result.get('requisitos', []) if r['requisito'] == 'ine'), {})
                checks = {'code': result.get('code') == 'OK',
                          'ine_state': ine.get('estado') == case['expected_ine_state'],
                          'complete': result.get('completo_segun_reglas') is case['expected_complete'],
                          'inference_count': len(calls) == case['expected_ocr_calls'],
                          'model': all(c.get('model') == 'qwen2.5vl:7b' for c in calls),
                          'transcription': len(comparisons) == len(expected_pages) and all(c['passed'] for c in comparisons),
                          'authenticity': result.get('aprobacion_bancaria') is None and result.get('titularidad_verificada') is False}
                if case.get('expected_incident'):
                    checks['incident'] = {'estado': case['expected_incident'], 'campo': 'vigencia'} in ine.get('incidencias', []) and ine.get('cumple') is None
                if calls:
                    checks['provenance'] = 'OCR no verificado' in result.get('aviso', '') and 'qwen2.5vl:7b' in result.get('aviso', '')
                row.update(result=result, trace=events, ocr_calls=len(calls), comparisons=comparisons,
                           checks=checks, status='APROBADO' if all(checks.values()) else 'FALLIDO')
            except Exception as error:
                row.update(status='ERROR_TECNICO', error_type=type(error).__name__, error=str(error))
                if trace_path.exists():
                    row['trace'] = json.loads(trace_path.read_text(encoding='utf-8'))
            row['seconds'] = round(time.perf_counter() - start, 3)
            rows.append(row)
            print(row['id'], row['status'], 'OCR:', row.get('ocr_calls'), 'checks:', row.get('checks'), flush=True)
            if row['status'] != 'APROBADO':
                break
    assert hashlib.sha256(args.base_datos.read_bytes()).hexdigest() == before
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps({'results': rows, 'database_unchanged': True,
                                 'no_cross_process_cache': True}, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Evidencia local:', output)


if __name__ == '__main__':
    main()
