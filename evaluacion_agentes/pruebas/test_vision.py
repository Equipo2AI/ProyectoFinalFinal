"""Métricas OCR y contratos del lote visual; no invocan modelos."""
import hashlib
import json

import pdfplumber
import pytest

from evaluacion_agentes.vision import MANIFEST, ROOT, score, extract_fields


def test_transcripcion_correcta_no_aprueba_documento_rechazado():
    from evaluacion_agentes.vision import final_status
    assert final_status({'passed': True}, {'type': None}, 'Documento fuera de alcance: rechazo') == 'FALLIDO'
    assert final_status({'passed': False}, {'type': 'ine'}, 'Texto') == 'FALLIDO'
    assert final_status({'passed': True}, {'type': 'ine'}, 'Texto') == 'APROBADO'


EXPECTED = {'persona': ['SUJETO FICTICIO'], 'registro': ['DE PRUEBA'],
            'emision': ['2026-01-15'], 'vigencia': ['2032-04-18'], 'curp': ['no incluida']}
TEXT = '\n'.join(k + ': ' + v[0] for k, v in EXPECTED.items())


def test_transcripcion_exacta_y_orden_campos():
    assert score(TEXT, EXPECTED)['passed']
    assert score('\n'.join(reversed(TEXT.splitlines())), EXPECTED)['passed']


def test_no_intercambia_emision_y_vencimiento():
    swapped = TEXT.replace('2026-01-15', 'TEMP').replace('2032-04-18', '2026-01-15').replace('TEMP', '2032-04-18')
    result = score(swapped, EXPECTED)
    assert not result['passed'] and result['incorrect'] == ['emision', 'vigencia']


def test_campos_omitidos_no_se_cuentan_como_correctos():
    result = score('Persona: SUJETO FICTICIO', EXPECTED)
    assert result['correct'] == ['persona'] and len(result['omitted']) == 4


def test_fecha_ausente_no_se_puede_inventar():
    missing = {**EXPECTED, 'vigencia': []}
    result = score(TEXT, missing)
    assert not result['passed'] and result['invented'] == ['vigencia']
    assert result['unexpected_dates'] == ['2032-04-18']


def test_fechas_contradictorias_se_conservan_ambas():
    expected = {**EXPECTED, 'vigencia': ['2030-02-11', '2034-02-11']}
    text = TEXT.replace('VIGENCIA', 'vigencia').replace('vigencia: 2032-04-18', 'vigencia: 2030-02-11\nvigencia: 2034-02-11')
    assert score(text, expected)['passed']
    assert not score(text.replace('\nvigencia: 2034-02-11', ''), expected)['passed']


def test_fixtures_visuales_congelados_y_pdf_realmente_sin_texto():
    manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
    assert manifest['synthetic'] and len(manifest['cases']) == 8
    for case in manifest['cases']:
        path = ROOT / case['file']
        assert hashlib.sha256(path.read_bytes()).hexdigest() == case['sha256']
        if case['input_type'] == 'pdf_escaneado':
            with pdfplumber.open(path) as pdf:
                assert len(pdf.pages) == len(case['expected_pages'])
                assert all(not (p.extract_text() or '').strip() for p in pdf.pages)


def test_instrumentacion_no_modifica_respuesta(monkeypatch, tmp_path):
    import importlib
    from evaluacion_agentes import mcp_vision
    agent = importlib.import_module('proyecto.agents.document_intelligence_agent')
    from proyecto.mcp_servers.document_intelligence_server import mcp
    from unittest.mock import Mock
    vision = Mock(return_value='Transcripción sintética')
    monkeypatch.setattr(agent, '_vision', vision)
    monkeypatch.setenv('PROYECTO_AUTH_DIR', str(tmp_path / 'auth'))
    monkeypatch.setenv('EVALUACION_VISION_TRAZA', str(tmp_path / 'trace.json'))
    seen = []
    monkeypatch.setattr(mcp, 'run', lambda: seen.append(agent._vision('prompt', 'ruta', 'modelo-doble')))
    mcp_vision.main()
    assert seen == ['Transcripción sintética']
    assert agent._vision is vision
    assert json.loads((tmp_path / 'trace.json').read_text(encoding='utf-8'))['model'] == 'modelo-doble'


def test_instrumentacion_rechaza_salida_fuera_del_laboratorio(monkeypatch, tmp_path):
    from evaluacion_agentes import mcp_vision
    monkeypatch.setenv('PROYECTO_AUTH_DIR', str(tmp_path / 'auth'))
    monkeypatch.setenv('EVALUACION_VISION_TRAZA', str(tmp_path.parent / 'externo.json'))
    with pytest.raises(ValueError):
        mcp_vision.main()
