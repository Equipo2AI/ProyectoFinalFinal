"""Comprobaciones de presentación sin login, modelos ni acceso documental."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from proyecto.ui.componentes import adjuntos, actualizar_adjuntos
from streamlit.testing.v1 import AppTest
import pytest


def test_adjuntos_no_exponen_rutas_y_escapan_html():
    resultado = adjuntos([
        {'nombre': r'C:\privado\estado.pdf', 'registrado': True},
        {'nombre': '<script>.png', 'registrado': False},
    ])
    assert 'privado' not in resultado
    assert 'estado.pdf' in resultado and 'Registrado' in resultado
    assert '<script>' not in resultado and '&lt;script&gt;' in resultado
    assert 'error de carga' in resultado


def test_iniciar_asocia_adjuntos_una_sola_vez():
    tree = ast.parse(Path('proyecto/ui/app.py').read_text(encoding='utf-8'))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'iniciar')

    class State(dict):
        __getattr__ = dict.__getitem__
        __setattr__ = dict.__setitem__

    state = State(pensando=False, mensajes=[], adjuntos_visuales=[
        {'nombre': 'uno.pdf', 'registrado': True},
        {'nombre': 'dos.pdf', 'registrado': True},
    ])
    namespace = {'st': SimpleNamespace(session_state=state, rerun=Mock())}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<iniciar>', 'exec'), namespace)
    namespace['iniciar']('Revisa estos archivos', archivo_path=[('ref', 'uno.pdf', 'documento')])
    namespace['iniciar']('Envío duplicado')
    assert len(state.mensajes) == 1
    assert len(state.mensajes[0]['adjuntos']) == 2
    assert 'adjuntos_visuales' not in state


def test_adjuntos_persisten_en_rerender_apptest():
    app = AppTest.from_string('''
import streamlit as st
from proyecto.ui.componentes import adjuntos
if 'historial' not in st.session_state:
    st.session_state.historial = [{'nombre': 'estado.pdf', 'registrado': True}]
with st.chat_message('user'):
    st.markdown(adjuntos(st.session_state.historial), unsafe_allow_html=True)
st.button('Otra actualización')
''').run()
    assert not app.exception
    assert 'estado.pdf' in app.markdown[0].value
    app.button[0].click().run()
    assert not app.exception
    assert len(app.chat_message) == 1
    assert 'estado.pdf' in app.markdown[0].value


def test_estado_visual_solo_cambia_con_evidencia_backend():
    files = [{'nombre': 'uno.pdf', 'referencia': 'referencia-interna', 'registrado': True}]
    actualizar_adjuntos(files, {'respuesta': 'Recibido'})
    assert 'estado' not in files[0]
    actualizar_adjuntos(files, {'estados_adjuntos': [
        {'referencia': 'referencia-interna', 'estado': 'Procesado'}]})
    assert 'Procesado' in adjuntos(files)
    assert 'referencia-interna' not in adjuntos(files)
    actualizar_adjuntos(files, {'code': 'ACCESO_DENEGADO'})
    assert files[0]['estado'] == 'Error'


@pytest.mark.parametrize('tema', ['oscuro', 'claro'])
def test_adjuntos_y_css_de_ambos_temas_cargan(tema):
    app = AppTest.from_string('''
import sys
from pathlib import Path
sys.path.insert(0, str(Path('proyecto').resolve()))
import streamlit as st
from ui import estilos, componentes
estilos.aplicar(st.session_state.tema_prueba)
with st.chat_message('user'):
    st.markdown(componentes.adjuntos([
        {'nombre': 'identificacion_sintetica.pdf', 'registrado': True},
        {'nombre': 'comprobante_sintetico.pdf', 'registrado': True},
        {'nombre': 'registro_sintetico.pdf', 'registrado': True},
    ]), unsafe_allow_html=True)
''')
    app.session_state['tema_prueba'] = tema
    app.run()
    assert not app.exception
    attachment_html = app.markdown[-1].value
    assert attachment_html.count('class="adjunto-chat"') == 3
    assert 'adjunto-nombre' in attachment_html and 'adjunto-estado' in attachment_html
