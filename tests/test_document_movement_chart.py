"""Cálculo determinista del detalle autorizado; sin inferencias ni SQL."""
from unittest.mock import Mock

import pytest

from proyecto.agents import document_questions as questions


@pytest.fixture
def document(monkeypatch):
    monkeypatch.setattr('proyecto.security.document_access.authorize_context', Mock())
    monkeypatch.setattr(questions, 'contextual_compatibility', lambda *a: {'status': 'compatible'})
    return {'incomplete': False, 'pages': [{'source': 'Documento, página 1', 'redacted': False,
        'text': 'Periodo: 01/04/2026 - 30/04/2026 Moneda: MXN\n'
                'SALDO INICIAL 99999.00\nMOVIMIENTOS DEL PERIODO\n'
                '02/04/2026 Transferencia recibida +$1,230.10\n'
                '03/04/2026 Compra -$230.05\nRESUMEN DE MOVIMIENTOS\n'
                'Total 99999.00'}]}


def test_totales_y_png_desde_movimientos(document):
    from decimal import Decimal
    from proyecto.charts import generar_grafica
    result = questions.movement_chart('Grafica los depósitos y retiros', document)
    assert result['calculation'] == {'depositos': '1230.10', 'retiros': '230.05',
        'movimientos': 2, 'moneda': 'MXN', 'periodo': {'desde': '01/04/2026', 'hasta': '30/04/2026'}}
    chart = generar_grafica(['Operacion', 'Importe'],
        [['Depósitos', Decimal('1230.10')], ['Retiros', Decimal('230.05')]],
        tipo='bar', eje_x='Operacion', eje_y='Importe', unidad='MXN')
    assert chart['png'].startswith(b'\x89PNG')
    assert chart['especificacion']['valores'] == [1230.1, 230.05]


@pytest.mark.parametrize('change', ['missing_sign', 'incomplete', 'truncated', 'invalid_date', 'missing_date'])
def test_no_inventa_totales(document, change):
    if change == 'incomplete':
        document['incomplete'] = True
    else:
        before, after = {'missing_sign': ('-$230.05', '$230.05'),
                         'truncated': ('RESUMEN DE MOVIMIENTOS', 'Fin sin cierre'),
                         'invalid_date': ('03/04/2026', '32/04/2026'),
                         'missing_date': ('03/04/2026 Compra', 'Compra')}[change]
        document['pages'][0]['text'] = document['pages'][0]['text'].replace(before, after)
    result = questions.movement_chart('Grafica los depósitos y retiros', document)
    assert result['code'] == 'SIN_EVIDENCIA'
    assert 'calculation' not in result


def test_denegacion_antes_de_calculo(document, monkeypatch):
    monkeypatch.setattr('proyecto.security.document_access.authorize_context', Mock(side_effect=PermissionError))
    with pytest.raises(PermissionError):
        questions.movement_chart('Grafica los depósitos y retiros', document)


def test_cero_solo_con_detalle_completo(document):
    document['pages'][0]['text'] = document['pages'][0]['text'].replace('03/04/2026 Compra -$230.05\n', '')
    assert questions.movement_chart('Grafica los depósitos y retiros', document)['calculation']['retiros'] == '0.00'
