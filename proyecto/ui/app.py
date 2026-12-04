"""Interfaz Streamlit del agente.

    python -m streamlit run proyecto/ui/app.py
"""

from __future__ import annotations

import shutil
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st

from servicio import (
    preguntar_orquestador,
    procesar_documento,
    procesar_adjuntos_chat,
    procesar_imagen_auto,
    reiniciar_orquestador,
)
from agents.document_intelligence_agent import (
    EXTENSIONES_DOCUMENTO,
    EXTENSIONES_IMAGEN,
    MAX_DOCUMENT_BYTES,
    MAX_IMAGE_BYTES,
)
from ui import componentes, estilos

TIPOS_ARCHIVO = sorted(
    extension.lstrip(".")
    for extension in EXTENSIONES_IMAGEN | EXTENSIONES_DOCUMENTO
)
MAX_ARCHIVO_BYTES = max(MAX_IMAGE_BYTES, MAX_DOCUMENT_BYTES)

SUGERENCIAS = [
    (
        "sug_0",
        "¿Qué medidas de seguridad exige la Ley Federal de Protección de "
        "Datos Personales en Posesión de los Particulares?",
    ),
    (
        "sug_1",
        "¿Cuántos clientes hay en la base y cómo se distribuyen por "
        "tipo de persona?",
    ),
    (
        "sug_2",
        "¿Qué dice el aviso de privacidad de Banamex sobre el tratamiento de "
        "datos personales?",
    ),
]

st.set_page_config(
    page_title="Asistente de Datos",
    page_icon=str(Path(__file__).parent / "icono.png"),
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.session_state.setdefault('tema', 'oscuro')
estilos.aplicar(st.session_state.tema)
from ui.login import identidad_actual, render_access
render_access()
from proyecto.security.local_auth import authenticated
from proyecto.security.document_access import invalidate_visible_state
with authenticated(st.session_state.auth_token):
    invalidate_visible_state(st.session_state)

for clave, valor in {
    "mensajes": [],
    "artefacto": None,
    "consulta_actual": None,
    "pensando": False,
    "consola_abierta": False,
    "tema": "oscuro",
    "archivo_actual": None,
    "archivo_nombre_actual": None,
    "archivo_tipo": None,
    "upload_dir": None,
}.items():
    if clave not in st.session_state:
        st.session_state[clave] = valor

modo_demo = False
puede_consultar = True  # render_access ya valido la identidad


def _limpiar_archivo() -> None:
    # Los originales registrados se eliminan por clear_session_documents/logout.
    st.session_state.upload_dir = None


def _guardar_archivo_chat(archivo) -> tuple[str, str, str] | None:
    """Guarda una imagen o documento enviado desde el chat."""
    if archivo is None:
        return None

    sufijo = Path(archivo.name).suffix.lower()
    if sufijo in EXTENSIONES_IMAGEN:
        tipo = "imagen"
        limite = MAX_IMAGE_BYTES
        etiqueta_limite = "10 MB"
    elif sufijo in EXTENSIONES_DOCUMENTO:
        tipo = "documento"
        limite = MAX_DOCUMENT_BYTES
        etiqueta_limite = "25 MB"
    else:
        st.error(f"Formato no soportado: {sufijo or 'sin extensión'}")
        return None

    if archivo.size > limite:
        st.error(f"El archivo supera el límite de {etiqueta_limite}.")
        return None

    from proyecto.security.document_access import store_upload, binding, authorize_file
    with authenticated(st.session_state.auth_token):
        reference = store_upload(archivo.getvalue(), sufijo, archivo.name)
        _, entry = authorize_file(reference)
        st.session_state.document_history_binding = binding()
    st.session_state.setdefault('history_document_ids', []).append(reference)
    return (reference if tipo == 'documento' else entry['path']), archivo.name, tipo


def iniciar(
    texto: str,
    archivo_path: str | list[tuple[str, str, str]] | None = None,
    archivo_nombre: str | None = None,
    archivo_tipo: str | None = None,
) -> None:
    if st.session_state.pensando:
        return
    st.session_state.mensajes.append({"rol": "user", "texto": texto,
                                     "adjuntos": st.session_state.pop("adjuntos_visuales", [])})
    st.session_state.consulta_actual = texto
    st.session_state.archivo_actual = archivo_path
    st.session_state.archivo_nombre_actual = archivo_nombre
    st.session_state.archivo_tipo = archivo_tipo
    st.session_state.pensando = True
    st.rerun()


def limpiar() -> None:
    from proyecto.security.document_access import clear_session_documents
    with authenticated(st.session_state.auth_token):
        cleanup = clear_session_documents()
    if cleanup['pending']:
        st.warning('Hay archivos temporales pendientes de eliminar; se reintentara su limpieza.')
    for key in ('documento_consultable', 'document_history_binding', 'history_document_ids'):
        st.session_state.pop(key, None)
    _limpiar_archivo()
    reiniciar_orquestador()
    st.session_state.mensajes = []
    st.session_state.artefacto = None
    st.session_state.consulta_actual = None
    st.session_state.archivo_actual = None
    st.session_state.archivo_nombre_actual = None
    st.session_state.archivo_tipo = None
    st.session_state.pensando = False
    st.session_state.consola_abierta = False
    st.rerun()


def boton_panel(abierta: bool) -> None:
    etiqueta = "Ocultar traza" if abierta else "Mostrar traza"
    clave = "btn_cerrar" if abierta else "btn_abrir"
    if st.button(etiqueta, key=clave, help=etiqueta):
        st.session_state.consola_abierta = not abierta
        st.rerun()


def boton_tema() -> None:
    if st.button("Cambiar tema", key="btn_tema", help="Cambiar entre claro y oscuro"):
        st.session_state.tema = "claro" if st.session_state.tema == "oscuro" else "oscuro"
        st.rerun()


def _mostrar_grafica(grafica, visualizacion=None):
    st.image(grafica, width='stretch')
    if visualizacion:
        details = ['Fuente: ' + ', '.join(visualizacion.get('fuente', []))]
        if visualizacion.get('unidad'):
            details.append('Unidad: ' + visualizacion['unidad'])
        period = visualizacion.get('periodo')
        if period:
            details.append('Periodo: ' + period['desde'] + ' a ' + period['hasta'])
        if visualizacion.get('consultado_en'):
            details.append('Consulta: ' + visualizacion['consultado_en'])
        if visualizacion.get('reutilizado'):
            details.append('Resultados anteriores; no se volvió a consultar la base')
        st.caption(' · '.join(details))


def _pasos(artefacto: dict) -> list[dict]:
    pasos = artefacto.get("pasos") or []
    if pasos:
        return pasos
    return [
        {"agente": agente, "accion": "Intervino en la consulta"}
        for agente in artefacto.get("agentes", [])
    ]


def panel_consola(artefacto: dict | None, pensando: bool) -> None:
    if artefacto is None:
        componentes.vacio_consola(pensando)
        return

    componentes.traza(_pasos(artefacto))

    if artefacto.get('integridad_documental'):
        with st.expander('Integridad documental: reglas verificables', expanded=False):
            st.json(artefacto['integridad_documental'])
    if artefacto.get('pertinencia_documental') or artefacto.get('metadatos_documentales'):
        with st.expander('Tipo, período y pertinencia de la consulta', expanded=False):
            st.json({'finalidad': artefacto.get('finalidad_documental'),
                     'pertinencia': artefacto.get('pertinencia_documental'),
                     'metadatos': artefacto.get('metadatos_documentales')})

    validacion = artefacto.get("validacion_documental")
    if validacion:
        with st.expander("Validación del tipo documental", expanded=False):
            st.json(validacion)
    if artefacto.get("evidencia_documental"):
        with st.expander("Evidencia del documento", expanded=False):
            st.json(artefacto["evidencia_documental"])
    if artefacto.get("calculo_documental"):
        with st.expander("Cálculo verificable", expanded=False):
            st.json(artefacto["calculo_documental"])

    aclaracion = artefacto.get("aclaracion") or {}
    if aclaracion.get("necesaria"):
        componentes.seccion("Aclaración")
        st.info(str(aclaracion.get("pregunta") or ""))
        opciones = [
            str(opcion)
            for opcion in aclaracion.get("opciones") or []
            if str(opcion).strip()
        ]
        if opciones:
            st.caption("Opciones: " + " · ".join(opciones))

    supuestos = artefacto.get("supuestos") or []
    if supuestos:
        componentes.seccion("Interpretación")
        st.caption(" ".join(str(supuesto) for supuesto in supuestos))

    error = artefacto.get("error")
    if error:
        componentes.error_consola(str(error))

    alertas = artefacto.get("alertas") or []
    if alertas:
        cuenta = "1 alerta" if len(alertas) == 1 else f"{len(alertas)} alertas"
        componentes.seccion("Alertas", cuenta)
        componentes.avisos(alertas)

    sql = artefacto.get("sql")
    datos = artefacto.get("datos") or []
    grafica = artefacto.get("grafica")
    fuentes = artefacto.get("fuentes") or []

    if grafica:
        componentes.seccion("Gráfica")
        _mostrar_grafica(grafica, artefacto.get('visualizacion'))
        st.download_button(
            "Descargar gráfica",
            data=grafica,
            file_name="grafica.png",
            mime="image/png",
            key="descargar_grafica",
            icon=":material/download:",
        )

    if datos:
        componentes.seccion("Datos", f"{len(datos)} filas")
        componentes.tabla_datos(datos)

    if sql:
        lineas = len(str(sql).strip().splitlines())
        componentes.seccion("Consulta SQL", f"{lineas} líneas")
        with st.expander("Ver consulta", expanded=False):
            st.code(sql, language="sql")

    if fuentes:
        cuenta = "1 fuente" if len(fuentes) == 1 else f"{len(fuentes)} fuentes"
        componentes.seccion("Fuentes", cuenta)
        componentes.fuentes(fuentes)

    modelo = artefacto.get("modelo")
    duracion = artefacto.get("duracion")
    nota = artefacto.get("nota")
    pie = " · ".join(
        parte
        for parte in (
            str(modelo) if modelo else "",
            f"{duracion:.1f} s" if duracion else "",
            str(nota) if nota else "",
        )
        if parte
    )
    if pie:
        componentes.pie(pie)


abierta = st.session_state.consola_abierta

with st.container(key="topbar"):
    columna_marca, columna_tema, columna_accion = st.columns(
        [1, 0.06, 0.06], vertical_alignment="center"
    )
    with columna_marca:
        componentes.cabecera(
            "Asistente de Datos",
            "Data Steward · Analytics · Documentos",
        )
    with columna_tema:
        boton_tema()
    with columna_accion:
        boton_panel(abierta)

if modo_demo:
    st.caption(
        "Modo demo: identidad sintética con alcance completo. No se solicita "
        "login; los datos son de prueba."
    )
elif not puede_consultar:
    st.info(
        "La interfaz está visible, pero para consultar falta iniciar sesión "
        "con el componente de acceso local."
    )

if st.query_params.get("login") == "1":
    from ui.login import render_login

    with st.sidebar:
        render_login()

if abierta:
    izquierda, derecha = st.columns([1.55, 1], gap="medium")
else:
    izquierda = st.container()

with izquierda:
    with st.container(key="chat"):
        if st.session_state.pensando:
            componentes.shimmer()
        with st.container(key="chat_head"):
            st.markdown('<span class="rotulo">Conversación</span>', unsafe_allow_html=True)
            if st.session_state.mensajes:
                if st.button("Limpiar", key="limpiar", help="Borrar la conversación y la traza"):
                    limpiar()

        with st.container(key="chat_scroll"):
            # Mantén separados el estado inicial y el historial. Las columnas de
            # sugerencias ya no comparten el mismo árbol de render con los mensajes.
            with st.container(key="chat_empty"):
                if not st.session_state.mensajes:
                    componentes.hero()
                    columnas = st.columns(3, gap="small")
                    for (clave, pregunta), columna in zip(SUGERENCIAS, columnas):
                        with columna:
                            if st.button(
                                pregunta,
                                key=clave,
                                width="stretch",
                                disabled=not puede_consultar or st.session_state.pensando,
                            ):
                                iniciar(pregunta)

            with st.container(key="chat_history"):
                if st.session_state.mensajes:
                    for indice, mensaje in enumerate(st.session_state.mensajes):
                        with st.container(key=f"chat_message_{indice}"):
                            with st.chat_message(mensaje["rol"]):
                                if mensaje.get("formato") == "texto":
                                    st.code(mensaje["texto"], language="text")
                                else:
                                    st.markdown(componentes.texto(mensaje["texto"]))
                                if mensaje.get('adjuntos'):
                                    visuales = mensaje['adjuntos']
                                    if st.session_state.pensando and indice == len(st.session_state.mensajes) - 1:
                                        visuales = [{**a, 'estado': 'Procesando'} for a in visuales]
                                    st.markdown(componentes.adjuntos(visuales), unsafe_allow_html=True)
                                if mensaje["rol"] == "assistant":
                                    grafica = mensaje.get("grafica")
                                    if grafica:
                                        _mostrar_grafica(grafica, mensaje.get('visualizacion'))
                                    st.markdown(
                                        componentes.meta_mensaje(
                                            mensaje.get("pasos"),
                                            mensaje.get("duracion"),
                                        ),
                                        unsafe_allow_html=True,
                                    )
                    if st.session_state.pensando:
                        if st.session_state.get("archivo_tipo") == "imagen":
                            estado = "Procesando imagen…"
                        elif st.session_state.get("archivo_tipo") == "documento":
                            estado = "Leyendo documento (un PDF escaneado puede tardar)…"
                        else:
                            estado = "Analizando la consulta…"
                        componentes.pensando(estado)

        if st.session_state.get("documento_consultable"):
            if st.session_state.pop("documento_nuevo", False):
                st.session_state.usar_documento = True
            st.toggle("Consultar el documento adjunto", key="usar_documento", disabled=st.session_state.pensando,
                      help="Desactívalo para volver al asistente general. Las consultas explícitas a SQLite o normativa conservan su ruta.")
        entrada = st.chat_input(
            "Hazme una consulta o adjunta un archivo",
            accept_file="multiple",
            file_type=TIPOS_ARCHIVO,
            max_upload_size=MAX_ARCHIVO_BYTES // (1024 * 1024),
            disabled=not puede_consultar or st.session_state.pensando,
        )
        if entrada and not st.session_state.pensando:
            if isinstance(entrada, str):
                texto = entrada.strip()
                archivos = []
            else:
                texto = (entrada.text or "").strip()
                archivos = list(entrada.files or [])

            if archivos:
                st.session_state.adjuntos_visuales = [
                    {'nombre': a.name, 'registrado': False} for a in archivos
                ]
                guardado = None
                if len(archivos) > 8 or (len(archivos) > 1 and any(Path(a.name).suffix.lower() != '.pdf' for a in archivos)):
                    st.error('Puedes adjuntar hasta ocho PDF juntos; otros formatos se procesan individualmente.')
                else:
                    try:
                        guardados = [_guardar_archivo_chat(a) for a in archivos]
                        for visual, registro in zip(st.session_state.adjuntos_visuales, guardados):
                            visual['registrado'] = bool(registro)
                            if registro:
                                visual['referencia'] = registro[0]
                    except (OSError, ValueError):
                        guardados = []
                        st.error('No se pudieron registrar los adjuntos. Comprueba tu sesión y vuelve a enviarlos; no se inició ningún análisis.')
                    guardado = guardados[0] if len(guardados) == 1 else None
                    if guardados and not all(guardados):
                        st.error('No se registraron todos los adjuntos; no se inició ningún análisis. Revisa los errores de carga.')
                    if guardados and all(guardados) and (len(guardados) > 1 or guardados[0][2] == 'documento' and Path(archivos[0].name).suffix.lower() == '.pdf'):
                        iniciar(texto or 'Analiza los documentos adjuntos.', archivo_path=guardados,
                                archivo_tipo='documentos')
                if guardado:
                    ruta, nombre, tipo = guardado
                    predeterminado = (
                        "Analiza la imagen adjunta y responde lo más útil."
                        if tipo == "imagen"
                        else "Analiza el documento adjunto y responde lo más útil."
                    )
                    iniciar(
                        texto or predeterminado,
                        archivo_path=ruta,
                        archivo_nombre=nombre,
                        archivo_tipo=tipo,
                    )
                if not st.session_state.pensando:
                    st.session_state.mensajes.append({
                        'rol': 'user', 'texto': texto or 'Adjuntos no enviados para análisis.',
                        'adjuntos': st.session_state.pop('adjuntos_visuales', []),
                    })
                    st.rerun()
            elif texto:
                iniciar(texto)

if abierta:
    with derecha:
        with st.container(key="consola"):
            with st.container(key="consola_head"):
                componentes.cabecera_consola(
                    st.session_state.artefacto, st.session_state.pensando
                )
            with st.container(key="consola_scroll"):
                panel_consola(st.session_state.artefacto, st.session_state.pensando)

# Autoscroll fuera del contenedor del chat. Si el iframe vive dentro de
# chat_scroll altera su scrollHeight y puede colapsar el layout durante el
# rerun. Se sigue el final solo mientras el usuario no consulte mensajes anteriores.
if "mensajes" in st.session_state:
    firma = f"{len(st.session_state.mensajes)}-{len(st.session_state.mensajes[-1].get('texto', '')) if st.session_state.mensajes else 0}-{int(abierta)}"
    st.iframe(
        f"""
        <script>
        const doc = window.parent.document;
        const instalar = () => {{
          const win = doc.defaultView;
          const ajustarAltura = () => {{
            const chat = doc.querySelector('.st-key-chat');
            if (!chat) return;
            const alto = Math.max(180, win.innerHeight - chat.getBoundingClientRect().top - 16);
            chat.style.setProperty('height', alto + 'px', 'important');
            chat.style.setProperty('min-height', '0', 'important');
          }};
          if (win.__keiAjustarAltura) win.removeEventListener('resize', win.__keiAjustarAltura);
          win.__keiAjustarAltura = ajustarAltura;
          win.addEventListener('resize', ajustarAltura);
          ajustarAltura();
          const contenedores = [...doc.querySelectorAll('.st-key-chat_scroll')];
          const el = contenedores.find((n) => n.offsetParent !== null && n.clientHeight > 0)
            || contenedores[contenedores.length - 1];
          if (!el) return;
          const previo = doc.__chatScroll;
          if (previo) {{
            previo.observer.disconnect();
            previo.el.removeEventListener('scroll', previo.onScroll);
          }}
          let seguir = previo ? previo.seguir : true;
          if (previo && !seguir) el.scrollTop = previo.top;
          const estado = {{el, seguir, top: el.scrollTop}};
          doc.__chatScroll = estado;
          estado.onScroll = () => {{
            estado.top = el.scrollTop;
            estado.seguir = el.scrollHeight - el.clientHeight - el.scrollTop < 8;
          }};
          el.addEventListener('scroll', estado.onScroll, {{passive: true}});
          const ajustar = () => {{
            if (estado.seguir) el.scrollTop = el.scrollHeight;
          }};
          estado.observer = new MutationObserver(ajustar);
          estado.observer.observe(el, {{childList: true, subtree: true, characterData: true}});
          ajustar();
        }};
        const inicio = performance.now();
        const bucle = () => {{
          instalar();
          if (performance.now() - inicio < 2200) setTimeout(bucle, 70);
        }};
        requestAnimationFrame(bucle);
        /* {firma} */
        </script>
        """,
        height=1,
    )



if st.session_state.pensando:
    try:
        tipo_archivo = st.session_state.get("archivo_tipo")
        if tipo_archivo == "documentos":
            artefacto = procesar_adjuntos_chat(st.session_state.archivo_actual,
                                             st.session_state.consulta_actual or '')
        elif tipo_archivo == "imagen":
            artefacto = procesar_imagen_auto(
                st.session_state.archivo_actual,
                st.session_state.consulta_actual or "",
                st.session_state.get("archivo_nombre_actual"),
            )
        elif tipo_archivo == "documento":
            artefacto = procesar_documento(
                st.session_state.archivo_actual,
                st.session_state.consulta_actual or "",
                st.session_state.get("archivo_nombre_actual"),
            )
        else:
            artefacto = preguntar_orquestador(
                st.session_state.consulta_actual or ""
            )
    except Exception as exc:  # noqa: BLE001
        mensaje = (
            "No pude completar la consulta. Verifica que el orquestador y los "
            "modelos estén disponibles e inténtalo de nuevo."
        )
        pasos = [
            {
                "agente": "orquestador",
                "accion": "Falló la consulta",
                "detalle": type(exc).__name__,
                "estado": "error",
            }
        ]
        st.session_state.artefacto = {
            "respuesta": mensaje,
            "pasos": pasos,
            "error": mensaje,
        }
        componentes.actualizar_adjuntos(st.session_state.mensajes[-1].get('adjuntos', []),
                                        st.session_state.artefacto)
        st.session_state.mensajes.append(
            {"rol": "assistant", "texto": mensaje, "pasos": pasos, "duracion": None}
        )
    else:
        pasos = artefacto.get("pasos") or []
        st.session_state.artefacto = artefacto
        componentes.actualizar_adjuntos(st.session_state.mensajes[-1].get('adjuntos', []), artefacto)
        st.session_state.mensajes.append(
            {
                "rol": "assistant",
                "texto": artefacto.get("respuesta", ""),
                "pasos": pasos,
                "duracion": artefacto.get("duracion"),
                "formato": artefacto.get("formato"),
                "grafica": artefacto.get("grafica"),
                'visualizacion': artefacto.get('visualizacion'),
            }
        )
    finally:
        st.session_state.pensando = False
        st.session_state.archivo_actual = None
        st.session_state.archivo_nombre_actual = None
        st.session_state.archivo_tipo = None
    st.rerun()
