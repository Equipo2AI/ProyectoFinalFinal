"""Contrato aislado del consumidor de páginas OCR; no ejecuta OCR real.

La transcripción se construye con el formato exacto que emite pdf_reader,
sobre PDF sin texto. Permite descartar una hipótesis sin nuevas inferencias.
"""
import pytest

from evaluacion_agentes.vision import FIXTURES


@pytest.mark.parametrize('case,pages', [('VO-05', 1), ('VO-06', 2)])
def test_paginas_ocr_con_saltos_reales_deben_conservarse(case, pages):
    from proyecto.agents.document_questions import extract_pages
    text = '\n\n'.join(f'## Página {i}\n> Fuente: OCR local (qwen2.5vl:7b)\n\n'
                         f'IDENTIFICACION INE - SIMULACION\nRegistro: ENSAYO {i}' for i in range(1, pages + 1))
    result, incomplete = extract_pages(FIXTURES / (case + '.pdf'), text)
    assert len(result) == pages and incomplete is True
    assert all('OCR no verificado' in item['source'] for item in result)


@pytest.mark.parametrize('mode,pages,model', [('ocr', '1-2', 'modelo-de-prueba'),
                                          ('auto', None, None), ('texto', '2', None)])
def test_wrapper_pdf_conserva_argumentos_nominales(monkeypatch, mode, pages, model):
    """Dobles solo para aislar el contrato; no prueban autorización ni OCR."""
    from contextlib import nullcontext
    import inspect
    from unittest.mock import Mock
    from proyecto.agents import pdf_reader
    from proyecto.security import document_access, local_auth
    signature = inspect.signature(pdf_reader._pdf_to_markdown)
    leaf = Mock(return_value='texto sintético')
    monkeypatch.setattr(pdf_reader, '_pdf_to_markdown', leaf)
    monkeypatch.setattr(local_auth, 'principal', Mock(return_value={}))
    monkeypatch.setattr(document_access, 'authorize_file', Mock(return_value=('ref', {'path': 'ruta-sintetica.pdf'})))
    monkeypatch.setattr(document_access, '_document_io', nullcontext)
    pdf_reader.pdf_to_markdown('ref', modo=mode, paginas=pages, modelo=model)
    bound = signature.bind(*leaf.call_args.args, **leaf.call_args.kwargs)
    assert bound.arguments['modelo'] == model
    assert bound.arguments['modo'] == mode and bound.arguments['paginas'] == pages
