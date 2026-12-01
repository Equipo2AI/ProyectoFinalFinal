"""Contratos del laboratorio documental; sin modificar reglas productivas."""
from datetime import date
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from evaluacion_agentes.correr import cargar_suites
from evaluacion_agentes.entorno import BD_ORIGEN, Laboratorio, RAIZ_REPO


def test_laboratorio_base_configurable_no_genera_base(tmp_path):
    missing = tmp_path / 'ausente.db'
    assert Laboratorio().bd_origen == BD_ORIGEN
    lab = Laboratorio(bd_origen=missing)
    with pytest.raises(FileNotFoundError):
        lab.preparar()
    assert not missing.exists() and lab.carpeta is None


def test_fixture_y_expectativas_manifest_sin_confundir_admision_con_cumplimiento():
    manifest = json.loads((RAIZ_REPO / 'tests/fixtures/concierge_final_pdf_holdout/manifest.json').read_text(encoding='utf-8'))
    suite = cargar_suites(['documentos'])[0]
    assert suite['fecha_referencia'] == manifest['date']
    assert [c['id'] for c in suite['casos'][:6]] == [f'DI-0{i}' for i in range(1, 7)]
    for case in suite['casos'][6:]:
        expected = next(c for c in manifest['cases'] if c['id'] == case['manifest_id'])
        assert expected['expected'] == 'indeterminado'
        assert case['documentos'] == [expected['file']]
        assert hashlib.sha256((RAIZ_REPO / expected['file']).read_bytes()).hexdigest() == expected['sha256']
        assert any(v.get('ruta') == 'completo_segun_reglas' and v['valor'] is False for v in case['verificaciones'])
        # El tipo de fechas_opuestas es reconocible; su vigencia no lo es.
        if case['manifest_id'] == 'fechas_opuestas':
            assert any(v.get('valor') == 'NO_VERIFICABLE' and 'vigencia' in v.get('ruta', '') for v in case['verificaciones'])


def test_fecha_instrumentada_solo_en_servidor_de_evaluacion(monkeypatch):
    from evaluacion_agentes import mcp_documentos
    from proyecto.agents import document_requirements as requirements
    from proyecto.mcp_servers.document_intelligence_server import mcp
    original = requirements.evaluate_requirement_metadata
    seen = []
    def run():
        result = requirements.evaluate_requirement_metadata([])
        seen.append(result['fecha_evaluacion'])
    monkeypatch.setenv('EVALUACION_FECHA_DOCUMENTAL', '2026-11-25')
    monkeypatch.setattr(mcp, 'run', run)
    mcp_documentos.main()
    assert seen == ['2026-11-25']
    assert requirements.evaluate_requirement_metadata is original


def test_ejecutor_fecha_no_cambia_herramienta_ni_referencias(monkeypatch):
    from contextlib import nullcontext
    from evaluacion_agentes.ejecutores import ejecutar_expediente
    from proyecto.mcp_servers import mcp_client
    lab = Mock()
    lab.sesion.side_effect = lambda role: nullcontext()
    lab.subir_pdf.side_effect = ['ref-autorizada']
    call = Mock(return_value=json.dumps({'fecha_evaluacion': '2026-11-25'}))
    monkeypatch.setattr(mcp_client, 'llamar_herramienta', call)
    suite = cargar_suites(['documentos'])[0]
    result = ejecutar_expediente(lab, suite, {'rol': 'normal', 'documentos': ['documento-sintetico.pdf']})
    assert result['error'] is None
    call.assert_called_once_with('evaluacion_agentes.mcp_documentos', 'evaluar_expediente_micuenta',
                                 {'documentos': ['ref-autorizada']}, env={'EVALUACION_FECHA_DOCUMENTAL': '2026-11-25'})
