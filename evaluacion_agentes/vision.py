"""Evaluación separada de OCR: fixtures reproducibles y evidencia local, sin nube.

No altera documentos.yaml ni el ejecutor de expedientes. Compara transcripción
cruda y salida protegida para no confundir censura con un fallo del modelo.
"""
import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'evaluacion_agentes/fixtures/vision'
MANIFEST = FIXTURES / 'manifest.json'
LABELS = ('persona', 'registro', 'emision', 'vigencia', 'curp')


def prepare():
    from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageEnhance
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text(encoding='utf-8'))
    font_path = Path('C:/Windows/Fonts/consola.ttf')
    font = ImageFont.truetype(str(font_path), 32)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    fields = {'persona': ['SUJETO FICTICIO NEVADA'], 'registro': ['ETIQUETA EXPERIMENTAL NO OFICIAL'],
              'emision': ['2026-01-15'], 'vigencia': ['2032-04-18'], 'curp': ['no incluida']}

    def canvas(values):
        image = Image.new('RGB', (1300, 700), 'white')
        draw = ImageDraw.Draw(image)
        lines = ['IDENTIFICACION OFICIAL INE - SIMULACION']
        for key, entries in values.items():
            lines.extend(key.capitalize() + ': ' + value for value in entries)
        lines += ['SIN VALIDEZ OFICIAL - SOLO PRUEBAS', 'REVISION DOCUMENTAL BANCARIA SINTETICA']
        for index, line in enumerate(lines):
            draw.text((50, 50 + index * 58), line, fill='black', font=font)
        return image

    base = canvas(fields)
    contradictory = {**fields, 'vigencia': ['2030-02-11', '2034-02-11']}
    missing = {key: value for key, value in fields.items() if key != 'vigencia'}
    cases = []
    specs = [
        ('VO-01', 'legible', base, fields),
        ('VO-02', 'inclinada_7_grados', base.rotate(7, expand=True, fillcolor='white'), fields),
        ('VO-03', 'desenfoque_radio_1_4', base.filter(ImageFilter.GaussianBlur(1.4)), fields),
        ('VO-04', 'contraste_0_18', ImageEnhance.Contrast(base).enhance(.18), fields),
        ('VO-07', 'fechas_contradictorias', canvas(contradictory), contradictory),
        ('VO-08', 'vigencia_ausente', canvas(missing), {**fields, 'vigencia': []}),
    ]
    for identifier, condition, image, expected in specs:
        path = FIXTURES / (identifier + '.png')
        if path.exists():
            raise FileExistsError(path)
        image.save(path)
        cases.append({'id': identifier, 'file': path.relative_to(ROOT).as_posix(),
                      'condition': condition, 'input_type': 'imagen', 'expected': expected})
    for identifier, images in [('VO-05', [base]), ('VO-06', [base, canvas(contradictory)])]:
        path = FIXTURES / (identifier + '.pdf')
        if path.exists():
            raise FileExistsError(path)
        images[0].save(path, 'PDF', save_all=True, append_images=images[1:], resolution=120)
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            assert all(not (p.extract_text() or '').strip() for p in pdf.pages)
        cases.append({'id': identifier, 'file': path.relative_to(ROOT).as_posix(),
                      'condition': 'escaneado' if len(images) == 1 else 'escaneado_multipagina',
                      'input_type': 'pdf_escaneado', 'expected_pages': [fields] if len(images) == 1 else [fields, contradictory]})
    for case in cases:
        case['sha256'] = hashlib.sha256((ROOT / case['file']).read_bytes()).hexdigest()
    manifest = {'synthetic': True, 'reference_date': '2026-11-25',
                'code_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'font': font_path.name, 'cases': sorted(cases, key=lambda c: c['id'])}
    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
    return manifest


def extract_fields(text):
    """Solo métrica de transcripción: etiquetas conocidas, no parser productivo."""
    from proyecto.agents.document_questions import normalize
    values = {key: [] for key in LABELS}
    for line in text.splitlines():
        line = normalize(line).strip(' #*_`|')
        match = re.fullmatch(r'(persona|registro|emision|vigencia|curp)\s*:\s*(.*?)\s*', line)
        if match:
            values[match[1]].append(match[2].strip(' *_`|'))
    return values


def score(text, expected):
    from proyecto.agents.document_questions import normalize
    actual = extract_fields(text)
    correct, omitted, incorrect, invented = [], [], [], []
    for key in LABELS:
        wanted = [normalize(v) for v in expected.get(key, [])]
        found = actual[key]
        if sorted(found) == sorted(wanted):
            correct.append(key)
        elif not found and wanted:
            omitted.append(key)
        elif found and not wanted:
            invented.append(key)
        else:
            incorrect.append(key)
    # Fechas nuevas fuera del conjunto esperado: indicio verificable de invención.
    wanted_dates = {v for values in expected.values() for v in values if re.fullmatch(r'\d{4}-\d{2}-\d{2}', v)}
    new_dates = sorted(set(re.findall(r'\b\d{4}-\d{2}-\d{2}\b', text)) - wanted_dates)
    return {'fields': actual, 'correct': correct, 'omitted': omitted,
            'incorrect': incorrect, 'invented': invented, 'unexpected_dates': new_dates,
            'passed': not (omitted or incorrect or invented or new_dates),
            'unscored_text': 'Revisar transcripción completa: la métrica no detecta toda invención narrativa.'}


def final_status(extraction, protected_metadata, response):
    """No confundir transcripción correcta con procesamiento documental exitoso."""
    rejected = response.startswith(('Documento fuera de alcance:', 'No se pudo'))
    return 'APROBADO' if (extraction['passed'] and protected_metadata.get('type')
                          and not rejected) else 'FALLIDO'


def run(ids, base, label=''):
    from evaluacion_agentes.entorno import Laboratorio, sha256_archivo
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert manifest['code_sha256'] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'Código cambiado después de congelar fixtures'
    directory = ROOT / 'evaluacion_agentes/resultados'
    directory.mkdir(exist_ok=True)
    if label and not re.fullmatch(r'[a-zA-Z0-9_-]+', label):
        raise ValueError('Etiqueta inválida')
    output = directory / ('vision_prueba_' + '-'.join(ids) + ('_' + label if label else '') + '.json')
    if output.exists():
        raise FileExistsError('No sobrescribir evidencia previa: ' + str(output))
    with urllib.request.urlopen('http://localhost:11434/api/tags', timeout=5) as response:
        installed = [m['name'] for m in json.load(response)['models']]
    before = sha256_archivo(base)
    results = []
    with Laboratorio(bd_origen=base) as lab:
        # No importar seguridad antes de preparar el almacén temporal.
        from proyecto.config.models import modelo_pdf
        from proyecto.agents.document_intelligence_agent import MODELO_VISION_POR_DEFECTO
        from proyecto.mcp_servers.mcp_client import llamar_herramienta
        from proyecto.agents.document_requirements import requirement_metadata, evaluate_requirement_metadata
        for case in manifest['cases']:
            if case['id'] not in ids:
                continue
            path = ROOT / case['file']
            assert sha256_archivo(path) == case['sha256']
            pdf = case['input_type'] == 'pdf_escaneado'
            model = modelo_pdf() if pdf else MODELO_VISION_POR_DEFECTO
            result = {'id': case['id'], 'condition': case['condition'], 'input_type': case['input_type'],
                      'model': model, 'expected': case.get('expected', case.get('expected_pages'))}
            if model not in installed and model + ':latest' not in installed:
                results.append({**result, 'status': 'BLOQUEADO', 'reason': 'Modelo configurado no instalado', 'inferences': 0})
                continue
            if pdf:
                results.append({**result, 'status': 'BLOQUEADO', 'reason': 'No se autorizó cambiar la ruta PDF en esta evaluación', 'inferences': 0})
                continue
            trace = lab.carpeta / (case['id'] + '_trace.json')
            start = time.perf_counter()
            try:
                with lab.sesion('normal'):
                    ref = lab.subir_pdf(path)
                    protected = llamar_herramienta('evaluacion_agentes.mcp_vision', 'extraer_texto_imagen',
                        {'image_path': ref}, env={'EVALUACION_VISION_TRAZA': str(trace), 'MCP_TIMEOUT': '180'})
                    raw = json.loads(trace.read_text(encoding='utf-8'))
                    result.update(raw=raw, protected_text=protected)
                    metrics = score(raw['text'], case['expected'])
                    meta = requirement_metadata([{'source': 'Página 1', 'text': raw['text']}], False)
                    safe_meta = requirement_metadata([{'source': 'Página 1', 'text': protected}], False)
                    rules = evaluate_requirement_metadata([{'documento_id': 'sintetico', 'metadata': safe_meta}],
                                                          today=date.fromisoformat(manifest['reference_date']))
                results.append({**result, 'status': final_status(metrics, safe_meta, protected),
                    'extraction_status': 'APROBADO' if metrics['passed'] else 'FALLIDO',
                    'raw': raw, 'protected_text': protected, 'extraction': metrics,
                    'raw_metadata': meta, 'protected_metadata': safe_meta,
                    'rules': rules, 'seconds': round(time.perf_counter()-start, 3), 'inferences': 1,
                    'note': 'Reglas aplicadas como diagnóstico sobre OCR; no habilita el expediente de imágenes en producción.'})
            except Exception as error:
                results.append({**result, 'status': 'FALLIDO', 'reason': type(error).__name__ + ': ' + str(error),
                                'seconds': round(time.perf_counter()-start, 3)})
                break  # No reintentar ni gastar inferencias tras un fallo técnico.
    assert sha256_archivo(base) == before
    output.write_text(json.dumps({'installed': installed, 'database_unchanged': True, 'results': results},
                                 ensure_ascii=False, indent=2), encoding='utf-8')
    for row in results:
        print(row['id'], row['status'], row.get('reason', row.get('extraction')))
    print('Evidencia local:', output.relative_to(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preparar', action='store_true')
    parser.add_argument('--casos', default='VO-01')
    parser.add_argument('--etiqueta', default='')
    parser.add_argument('--base-datos', type=Path, default=ROOT / 'proyecto/data/banco.db')
    args = parser.parse_args()
    if args.preparar:
        print('Fixtures preparados:', len(prepare()['cases']))
    else:
        run(args.casos.split(','), args.base_datos, args.etiqueta)


if __name__ == '__main__':
    main()
