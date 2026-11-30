"""Comprobación optativa de permisos de imagen con MCP real, sin OCR.

EVAL_VISION_MCP_DB debe apuntar a una base existente. Ejecutar este archivo
en un proceso pytest independiente para montar auth antes de importar seguridad.
"""
import os
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv('EVAL_VISION_MCP_DB'), reason='MCP real optativo: indicar base existente')
def test_mcp_imagen_denegada_no_llega_a_vision():
    from evaluacion_agentes.entorno import Laboratorio
    from evaluacion_agentes.vision import FIXTURES
    with Laboratorio(bd_origen=Path(os.environ['EVAL_VISION_MCP_DB'])) as lab:
        from proyecto.mcp_servers.mcp_client import llamar_herramienta
        from proyecto.security.document_access import store_upload
        image = FIXTURES / 'VO-01.png'
        with lab.sesion('normal'):
            reference = store_upload(image.read_bytes(), '.png', image.name)
        for role, argument, anonymous in [('normal_2', reference, False),
                                           ('normal', str(image), False),
                                           ('normal', reference, True)]:
            trace = lab.carpeta / ('denegado_' + str(anonymous) + role + '.json')
            env = {'EVALUACION_VISION_TRAZA': str(trace), 'MCP_TIMEOUT': '30'}
            if anonymous:
                env['PROYECTO_AUTH_TOKEN'] = ''
            with lab.sesion(role):
                with pytest.raises(Exception, match='Error|error|denegad|autenticad|expirad|pertenece'):
                    llamar_herramienta('evaluacion_agentes.mcp_vision', 'extraer_texto_imagen',
                                      {'image_path': argument}, env=env)
            assert not trace.exists(), 'No debe producirse transcripción de la imagen denegada'
