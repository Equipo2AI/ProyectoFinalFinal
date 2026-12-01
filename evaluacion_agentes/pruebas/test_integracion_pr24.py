"""Conciliacion PR24: configuracion, privacidad y plan contextual; sin modelos."""
from pathlib import Path
from unittest.mock import Mock
import pytest

@pytest.mark.parametrize('source', ['environment', 'yaml'])
def test_sqlite_configurada_y_override_independiente(tmp_path, monkeypatch, source):
    from evaluacion_agentes import entorno
    monkeypatch.setattr(entorno, 'RAIZ_REPO', tmp_path)
    configured = tmp_path / 'proyecto' / 'bd' / 'configurada.db'
    if source == 'environment':
        monkeypatch.setenv('DATABASE_URL', 'sqlite:///' + configured.as_posix())
    else:
        monkeypatch.delenv('DATABASE_URL', raising=False)
        folder = tmp_path / 'proyecto' / 'config'
        folder.mkdir(parents=True)
        (folder / 'data_connection.yaml').write_text('data_source:\n  type: sqlite\n  path: ./bd/configurada.db\n', encoding='utf-8')
    assert entorno._ruta_base_origen() == configured.resolve()
    override = tmp_path / 'explicitamente.db'
    lab = entorno.Laboratorio(bd_origen=override)
    assert lab.bd_origen == override
    with pytest.raises(FileNotFoundError):
        lab.preparar()
    assert not configured.exists() and not override.exists()

@pytest.mark.parametrize('url', ['sqlite:///:memory:', 'postgresql:///prueba'])
def test_laboratorio_rechaza_fuentes_no_copiables(monkeypatch, url):
    from evaluacion_agentes import entorno
    monkeypatch.setenv('DATABASE_URL', url)
    with pytest.raises(ValueError):
        entorno._ruta_base_origen()

@pytest.mark.parametrize('value', ['AAAA900101ABC', 'AAAA900101HDFBBB01'])
def test_diagnostico_pii_no_revela_prefijo(value):
    from evaluacion_agentes.reglas import sin_pii
    passed, message = sin_pii({'texto': value}, {})
    assert passed is False and value[:4] not in message and 'valor omitido' in message

def test_plan_contextual_adaptado_sin_planificacion_o_ejecucion_duplicada(monkeypatch):
    from proyecto.orchestration import grafo
    planner = Mock(side_effect=AssertionError('No volver a planificar'))
    monkeypatch.setattr(grafo, 'planear_pasos_hibrido', planner)
    executor = Mock(return_value={'resultados': {'document_intelligence': {'estado': 'ok', 'respuesta': 'evidencia sintetica'}}, 'trazas': [], 'errores': []})
    monkeypatch.setitem(grafo._EJECUTORES, 'document_intelligence', executor)
    state = {'consulta': 'Consulta documental', 'contexto_documentos': 'evidencia autorizada',
             'plan_conversacional': {'rutas': ['document_intelligence', 'document_intelligence'], 'subpreguntas': ['pregunta contextual']}}
    plan = grafo._nodo_planear(state)
    assert len(plan['pasos']) == 1 and plan['subpreguntas'] == ['pregunta contextual']
    output = grafo._nodo_ejecutar({**state, **plan})
    assert not output['errores'] and executor.call_count == 1
    assert executor.call_args.args[0]['contexto_documentos'] == state['contexto_documentos']
    planner.assert_not_called()
