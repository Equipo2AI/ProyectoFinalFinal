"""El texto generado no puede cambiar la aplicabilidad del backend."""
import pytest

from proyecto.orchestration.perfil_respuesta import (
    _redaccion_documental_coherente, detectar_perfil, redactar_respuesta,
)


def evaluation():
    return {'concierge': {'completo_segun_reglas': False, 'requisitos': [
        {'requisito': 'curp', 'aplica': False, 'estado': None, 'incidencias': []},
    ]}}


@pytest.mark.parametrize('text', [
    'Falta el CURP, que es el documento pendiente para completar el expediente.',
    'La CURP sigue pendiente.', 'La CURP es obligatoria.',
    'Necesitas presentar la CURP.', 'Se requiere la CURP.',
    'La CURP no es obligatoria, pero falta presentarla.',
    'No falta la INE, pero la CURP es un requisito pendiente.',
    'La INE no falta y la CURP es obligatoria.',
    'Para completar el expediente, te faltan:\n\n- **CURP**: no se ha aportado ningún documento.',
    'Documentos pendientes:\n- CURP',
])
def test_no_aplicable_no_se_convierte_en_pendiente(text):
    assert not _redaccion_documental_coherente(text, 'No se requiere la constancia CURP.', evaluation())


@pytest.mark.parametrize('text', [
    'No se requiere la constancia CURP.', 'No falta la CURP.',
    'La CURP no es obligatoria.', 'No necesitas presentar la CURP por separado.',
    'La CURP no queda pendiente.',
    'No te faltan:\n- CURP',
])
def test_explicacion_correcta_de_no_obligatoriedad(text):
    assert _redaccion_documental_coherente(text, 'No se requiere la constancia CURP.', evaluation())


def test_vencido_y_no_aplicabilidad_se_conservan_en_respaldo():
    facts = ['La identificación está vencida. Incidencia VENCIDO.',
             'No se requiere la constancia CURP.']
    results = evaluation()
    results['concierge']['requisitos'].append({'requisito': 'ine', 'aplica': True,
        'estado': 'PRESENTE', 'incidencias': [{'estado': 'VENCIDO'}]})
    answer = redactar_respuesta('¿Qué me falta y qué debo renovar?', '\n'.join(facts),
        detectar_perfil('normal', '¿Qué me falta?'), results, 'modelo-no-ejecutado',
        llamar_modelo=lambda *args: 'La identificación está vencida. Falta la CURP.',
        hechos_protegidos=facts)
    assert answer == '\n'.join(facts)
    assert 'VENCIDO' in answer and 'Falta la CURP' not in answer


def test_no_permite_convertir_ine_vencida_en_vigente():
    results = evaluation()
    results['concierge']['requisitos'].append({'requisito': 'ine', 'aplica': True,
        'estado': 'PRESENTE', 'incidencias': [{'estado': 'VENCIDO'}]})
    facts = 'La identificación está vencida. No se requiere la CURP.'
    assert not _redaccion_documental_coherente('La identificación está vigente. No se requiere la CURP.', facts, results)


def test_encabezado_de_faltantes_tambien_aplica_a_curp_y_rfc():
    results = evaluation()
    results['concierge']['requisitos'].extend([
        {'requisito': 'rfc', 'aplica': False, 'estado': None, 'incidencias': []},
        {'requisito': 'ine', 'aplica': True, 'estado': 'PRESENTE', 'incidencias': [{'estado': 'VENCIDO'}]},
    ])
    facts = ['La identificación está vencida. Incidencia VENCIDO.']
    generated = ('Para completar el expediente, te faltan:\n\n'
        '- **CURP**: no se ha aportado ningún documento.\n'
        '- **RFC**: no se ha aportado ningún documento.\n\n'
        'La identificación está vencida. Incidencia VENCIDO.')
    answer = redactar_respuesta('¿Qué me falta?', '\n'.join(facts),
        detectar_perfil('normal', '¿Qué me falta?'), results, 'modelo-no-ejecutado',
        llamar_modelo=lambda *args: generated, hechos_protegidos=facts)
    assert answer == '\n'.join(facts)
