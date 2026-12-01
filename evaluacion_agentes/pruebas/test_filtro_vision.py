"""Regresiones del filtro de imagen, sin modelos ni modificación de fixtures."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TEXT = ('IDENTIFICACION OFICIAL INE - SIMULACION\n'
                 'Persona: SUJETO FICTICIO NEVADA\n'
                 'Registro: ETIQUETA EXPERIMENTAL NO OFICIAL\n'
                 'Emision: 2026-01-15\nVigencia: 2032-04-18\nCURP: no incluida')


def test_reproduce_rechazo_lexico_con_ocr_real_previo():
    from proyecto.agents.document_relevance import filtrar_documento, es_rechazo
    evidence = ROOT / 'evaluacion_agentes/resultados/vision_prueba_VO-01_evaluador-corregido.json'
    text = json.loads(evidence.read_text(encoding='utf-8'))['results'][0]['raw']['text'] if evidence.exists() else EXPECTED_TEXT
    assert es_rechazo(filtrar_documento(text, 'sin_pistas.png', modo='rules'))


@pytest.mark.parametrize('name', ['archivo.png', 'cometa.png', 'INE_CURP_domicilio.png'])
def test_estructura_y_reglas_no_dependen_del_nombre(name):
    from proyecto.agents.document_relevance import filtrar_imagen_documental
    result = filtrar_imagen_documental(EXPECTED_TEXT, name)
    assert result.startswith(EXPECTED_TEXT)
    assert 'INE: VALIDO_SEGUN_REGLAS' in result
    assert 'no certifican autenticidad' in result


@pytest.mark.parametrize('text', [
    EXPECTED_TEXT.replace('Vigencia: 2032-04-18', 'Vigencia: 2030-02-11\nVigencia: 2034-02-11'),
    EXPECTED_TEXT.replace('Vigencia: 2032-04-18\n', ''),
    'IDENTIFICACION OFICIAL INE - SIMULACION',
    'CONSTANCIA CURP\nNombre: [nombre]\nCURP: [valor]',
    'Articulo educativo: ejemplo de campos\n' + EXPECTED_TEXT,
    EXPECTED_TEXT + '\nCONSTANCIA CURP - SIMULACION\nPersona: SUJETO FICTICIO',
])
def test_ambiguos_no_se_aceptan_por_estructura(text):
    from proyecto.agents.document_relevance import filtrar_imagen_documental
    result = filtrar_imagen_documental(text, 'documento.png')
    assert result.startswith('NO_VERIFICABLE:')
    assert 'VALIDO_SEGUN_REGLAS' not in result


def test_imagen_no_documental_con_palabras_no_es_suficiente():
    from proyecto.agents.document_relevance import filtrar_imagen_documental, es_rechazo
    assert es_rechazo(filtrar_imagen_documental('Una cometa tiene escritas las palabras INE, CURP y domicilio.', 'ine.png'))


def test_vencimiento_se_evalua_despues_de_reconocer():
    from proyecto.agents.document_relevance import filtrar_imagen_documental
    result = filtrar_imagen_documental(EXPECTED_TEXT.replace('2032-04-18', '2020-04-18'), 'x.png')
    assert 'INE: PRESENTE' in result and 'VENCIDO' in result


def test_imagen_de_politica_sin_perfil_conserva_filtro_general():
    from proyecto.agents.document_relevance import filtrar_imagen_documental, filtrar_documento
    text = 'Aviso de privacidad. Protección de datos personales. Gobierno de datos del banco.'
    assert filtrar_imagen_documental(text, 'politica.png') == filtrar_documento(text, 'politica.png', modo='rules')


def test_servidor_y_respaldo_local_aplican_misma_decision(monkeypatch):
    from proyecto.mcp_servers import document_intelligence_server as server
    from proyecto.agents.document_relevance import filtrar_imagen_documental
    from unittest.mock import Mock
    monkeypatch.setattr(server, 'ocr_image', Mock(invoke=Mock(return_value=EXPECTED_TEXT)))
    assert server.extraer_texto_imagen('no-se-lee.png') == filtrar_imagen_documental(EXPECTED_TEXT, 'otro.png')


def test_no_verificable_no_se_incorpora_como_evidencia_ni_llama_llm(monkeypatch):
    import proyecto.servicio as service
    from unittest.mock import Mock
    orchestrator = Mock(side_effect=AssertionError('No debe registrar ni reformular incertidumbre'))
    monkeypatch.setattr(service, '_get_orquestador', orchestrator)
    monkeypatch.setattr(service, 'preguntar_orquestador', orchestrator)
    message = 'NO_VERIFICABLE: faltan campos inequívocos.'
    result = service._responder_con_archivo('Revisa', 'no-se-abre.png', 'imagen.png', 'imagen', 'ocr', message, [], [])
    assert result['code'] == 'NO_VERIFICABLE' and result['respuesta'] == message
    orchestrator.assert_not_called()
