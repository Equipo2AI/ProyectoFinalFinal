"""Autorización de PDF escaneado e imagen por MCP real; no invoca OCR.

Ejecutar este archivo en un proceso independiente con EVAL_PDF_MCP_DB
apuntando a una SQLite existente para aislar el almacén antes de importar auth.
"""
import os
import json
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv('EVAL_PDF_MCP_DB'), reason='Prueba MCP real optativa con base existente')
@pytest.mark.parametrize('tool', ['convertir_documento_markdown', 'evaluar_expediente_micuenta'])
@pytest.mark.parametrize('fixture', ['VO-05.pdf', 'VO-01.png'])
def test_pdf_ajeno_sin_registro_y_anonimo_no_llegan_al_lector(tool, fixture):
    from evaluacion_agentes.entorno import Laboratorio
    from evaluacion_agentes.vision import FIXTURES
    with Laboratorio(bd_origen=Path(os.environ['EVAL_PDF_MCP_DB'])) as lab:
        from proyecto.mcp_servers.mcp_client import llamar_herramienta
        image = FIXTURES / fixture
        with lab.sesion('normal'):
            reference = lab.subir_pdf(image)
        for number, (role, argument, anonymous) in enumerate([
            ('normal_2', reference, False), ('normal', str(image), False), ('normal', reference, True),
        ]):
            trace = lab.carpeta / f'denegado_pdf_{number}.json'
            env = {'EVALUACION_PDF_TRAZA': str(trace), 'DOCUMENT_PDF_MODEL': 'qwen2.5vl:7b', 'MCP_TIMEOUT': '30'}
            if anonymous:
                env['PROYECTO_AUTH_TOKEN'] = ''
            with lab.sesion(role):
                if tool == 'evaluar_expediente_micuenta':
                    result = llamar_herramienta('evaluacion_agentes.mcp_pdf_diagnostico', tool,
                                               {'documentos': [argument]}, env=env)
                    assert json.loads(result)['code'] == 'ACCESO_DENEGADO'
                else:
                    with pytest.raises(Exception, match='Error|error|denegad|autenticad|expirad|pertenece'):
                        llamar_herramienta('evaluacion_agentes.mcp_pdf_diagnostico', tool,
                                          {'file_path': argument, 'modo': 'auto'}, env=env)
            assert not trace.exists(), 'El lector y visión no deben ejecutarse antes de autorizar'
