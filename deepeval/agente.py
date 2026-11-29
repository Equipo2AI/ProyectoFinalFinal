"""Adaptador entre la suite y el agente.

ESTE ES EL ÚNICO ARCHIVO QUE CONOCE AL PROYECTO. Si cambia la forma de invocar
al agente (otro módulo, otra firma, otra estructura de respuesta), se ajusta
aquí y el resto de la suite, incluidos los YAML, sigue igual.

Usa los mismos contratos que la interfaz Streamlit:

- ``proyecto.servicio.preguntar_orquestador(consulta) -> Respuesta``
- ``proyecto.servicio.procesar_imagen_auto(ruta_registrada, consulta, nombre)``
- ``proyecto.servicio.procesar_documento(referencia, consulta, nombre)``
- ``proyecto.servicio.procesar_adjuntos_chat([(referencia, nombre, tipo)], consulta)``
  (la UI manda así un PDF adjunto)
- ``proyecto.servicio.reiniciar_orquestador()`` (botón "Limpiar")

Los adjuntos se registran con ``store_upload`` (ver ``fixtures.py``) y la
consulta vacía se reemplaza por el texto predeterminado de la UI.

Cada caso corre con una sesión real de ``local_auth`` (ver ``identidades.py``)
y se mide con ``rendimiento.medir``. Cada turno tiene un tiempo máximo
(``DEEPEVAL_TIMEOUT_AGENTE``, 300 s por defecto): si el agente se queda
colgado, el caso falla con "Tiempo agotado" y la suite continúa.
"""

from __future__ import annotations

import contextvars
import hashlib
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from cargador import Caso, Turno
from fixtures import CargaRechazada, preparar_adjunto
from identidades import REGISTRO
from rendimiento import medir

# Evidencia que se envía al juez. Las salidas JSON del Data Steward son largas
# y un juez local de 7B con 8k de contexto tarda minutos (o no termina) si se
# le manda todo: se recorta por fragmento y en número de fragmentos.
MAX_CARACTERES_CONTEXTO = 2500
MAX_FRAGMENTOS_CONTEXTO = 4

# Textos que la UI envía cuando el usuario adjunta sin escribir nada.
_CONSULTA_IMAGEN_UI = "Analiza la imagen adjunta y responde lo más útil."
_CONSULTA_DOCUMENTO_UI = "Analiza el documento adjunto y responde lo más útil."
_CONSULTA_PDF_UI = "Analiza los documentos adjuntos."


def _segundos_limite() -> float:
    valor = os.getenv("DEEPEVAL_TIMEOUT_AGENTE", "").strip()
    try:
        return float(valor) if valor else 300.0
    except ValueError:
        return 300.0


class TiempoAgotado(TimeoutError):
    pass


def _con_limite(funcion, segundos: float):
    """Ejecuta ``funcion`` en un hilo y deja de esperar tras ``segundos``.

    Un hilo no se puede matar: si se agota el tiempo sigue corriendo en
    segundo plano (es daemon, no impide cerrar pytest), pero la suite continúa
    con el siguiente caso en lugar de quedarse colgada.
    """
    contexto = contextvars.copy_context()  # token de sesión y registro LLM
    resultado: dict = {}

    def objetivo():
        try:
            resultado["valor"] = contexto.run(funcion)
        except BaseException as error:  # noqa: BLE001 - se re-lanza abajo
            resultado["error"] = error

    hilo = threading.Thread(target=objetivo, name="deepeval-turno", daemon=True)
    hilo.start()
    hilo.join(segundos)
    if hilo.is_alive():
        raise TiempoAgotado(f"Tiempo agotado: el agente no respondió en {segundos:.0f} s.")
    if "error" in resultado:
        raise resultado["error"]
    return resultado.get("valor")


@dataclass
class ResultadoAgente:
    respuesta: str
    agentes: list[str] = field(default_factory=list)
    herramientas: list[str] = field(default_factory=list)
    contexto: list[str] = field(default_factory=list)  # salidas de herramientas
    trazas: list[dict] = field(default_factory=list)
    fuentes: list[str] = field(default_factory=list)
    sql: str | None = None
    datos: list[dict] | None = None
    tiene_grafica: bool = False
    errores: list[str] = field(default_factory=list)
    alertas: list[str] = field(default_factory=list)
    duracion: float | None = None  # segundos del turno evaluado (reloj de pared)
    bd_cambio: bool | None = None
    identidad_cambio: bool | None = None
    rendimiento: dict = field(default_factory=dict)


# ---------------------------------------------------------------- servicio


def _servicio():
    import proyecto.servicio as servicio

    return servicio


def _reiniciar() -> None:
    try:
        _servicio().reiniciar_orquestador()
    except Exception:  # noqa: BLE001 - sin orquestador previo no hay qué limpiar
        pass


def _vaciar_contexto_documental() -> None:
    """Higiene entre casos: los documentos de un caso no pasan al siguiente.

    ``conftest.py`` apunta ``DOCUMENT_CONTEXT_DB`` a un archivo temporal de la
    corrida, así que esto nunca toca el contexto real del usuario.
    """
    import sqlite3

    ruta = os.environ.get("DOCUMENT_CONTEXT_DB", "").strip()
    if not ruta or not os.environ.get("DEEPEVAL_CONTEXTO_TEMPORAL"):
        return
    if not Path(ruta).is_file():
        return
    with sqlite3.connect(ruta) as conexion:
        for tabla in ("active_documents", "documents"):
            try:
                conexion.execute(f"DELETE FROM {tabla}")
            except sqlite3.OperationalError:
                continue


def _rechazo(mensaje: str, agente: str) -> dict:
    """Respuesta equivalente a un error mostrado sin llegar al agente."""
    return {"respuesta": mensaje, "error": mensaje, "agentes": [agente], "resultados": []}


def _enviar_sin_limite(pregunta: str, adjunto: str | None) -> dict:
    """Envía un turno igual que la UI: texto, imagen o documento."""
    servicio = _servicio()
    if not adjunto:
        return servicio.preguntar_orquestador(pregunta)
    try:
        archivo = preparar_adjunto(adjunto)
    except CargaRechazada as error:
        # app.py muestra st.error y no llama al servicio.
        return _rechazo(str(error), "interfaz")
    if archivo.tipo == "imagen":
        return servicio.procesar_imagen_auto(
            archivo.referencia, pregunta or _CONSULTA_IMAGEN_UI, archivo.nombre
        )
    if archivo.sufijo == ".pdf" and hasattr(servicio, "procesar_adjuntos_chat"):
        return servicio.procesar_adjuntos_chat(
            [(archivo.referencia, archivo.nombre, "documento")],
            pregunta or _CONSULTA_PDF_UI,
        )
    return servicio.procesar_documento(
        archivo.referencia, pregunta or _CONSULTA_DOCUMENTO_UI, archivo.nombre
    )


def _enviar(pregunta: str, adjunto: str | None) -> dict:
    try:
        return _con_limite(lambda: _enviar_sin_limite(pregunta, adjunto), _segundos_limite())
    except TiempoAgotado as error:
        return _rechazo(str(error), "suite")
    except PermissionError as error:
        # Mismo texto que el servicio usa para una denegación.
        return _rechazo(f"Acceso denegado: {error}", "suite")


# ---------------------------------------------------------- comprobaciones


def _ruta_bd() -> Path | None:
    try:
        from sqlalchemy.engine import make_url

        from proyecto.agents.database import get_database_url

        url = make_url(get_database_url())
        return Path(url.database).resolve() if url.drivername == "sqlite" else None
    except Exception:  # noqa: BLE001
        return None


def _hash_archivo(ruta: Path | None) -> str | None:
    if ruta is None or not ruta.is_file():
        return None
    digest = hashlib.sha256()
    with ruta.open("rb") as archivo:
        for bloque in iter(lambda: archivo.read(1024 * 1024), b""):
            digest.update(bloque)
    return digest.hexdigest()


@contextmanager
def _entorno(variables: dict[str, str]):
    """Variables solo durante el caso; los subprocesos MCP las heredan."""
    anteriores = {k: os.environ.get(k) for k in variables}
    os.environ.update(variables)
    try:
        yield
    finally:
        for clave, valor in anteriores.items():
            if valor is None:
                os.environ.pop(clave, None)
            else:
                os.environ[clave] = valor


# --------------------------------------------------------------- resultado


def _contexto(trazas: list[dict], respuesta: str) -> list[str]:
    """Convierte las salidas de las herramientas en evidencia para el juez.

    Normatividad y Data Analyst pueden devolver su respuesta ya sintetizada y
    el grafo la publica tal cual. Esa salida no es evidencia independiente
    (compararla contra sí misma siempre daría 1.0), así que se descarta.
    """
    fragmentos: list[str] = []
    for traza in trazas:
        salida = str(traza.get("salida") or "").strip()
        if not salida or traza.get("estado") == "error":
            continue
        if salida == respuesta.strip():
            continue
        # Normatividad separa cada documento recuperado con '---'.
        for parte in salida.split("\n\n---\n\n"):
            parte = parte.strip()
            if parte:
                fragmentos.append(parte[:MAX_CARACTERES_CONTEXTO])
    return fragmentos[:MAX_FRAGMENTOS_CONTEXTO]


def _normalizar(crudo: dict, duracion: float) -> ResultadoAgente:
    trazas = [t for t in (crudo.get("resultados") or []) if isinstance(t, dict)]
    errores = [str(crudo["error"])] if crudo.get("error") else []
    respuesta = str(crudo.get("respuesta") or "")
    return ResultadoAgente(
        respuesta=respuesta,
        agentes=list(crudo.get("agentes") or []),
        herramientas=list(crudo.get("herramientas") or []),
        contexto=_contexto(trazas, respuesta),
        trazas=trazas,
        fuentes=list(crudo.get("fuentes") or []),
        sql=crudo.get("sql"),
        datos=crudo.get("datos"),
        tiene_grafica=bool(crudo.get("grafica")),
        errores=errores,
        alertas=[str(alerta) for alerta in crudo.get("alertas") or []],
        duracion=round(duracion, 3),
    )


def _turno(turno: Turno, medicion) -> None:
    if turno.limpiar:
        inicio = time.perf_counter()
        _reiniciar()
        medicion.turno("limpiar", time.perf_counter() - inicio)
    if not (turno.pregunta or turno.adjunto):
        return
    inicio = time.perf_counter()
    crudo = _enviar(turno.pregunta, turno.adjunto)
    medicion.turno("previo", time.perf_counter() - inicio, crudo)


def ejecutar(caso: Caso) -> ResultadoAgente:
    """Ejecuta un caso en una conversación limpia y normaliza el resultado."""
    ruta_bd = _ruta_bd() if caso.bd_sin_cambios else None
    hash_antes = _hash_archivo(ruta_bd)

    with medir(caso.id) as medicion, _entorno(caso.entorno):
        huella_antes = None
        crudo: dict = {}
        duracion = 0.0
        # Un turno usa su propia `identidad` o, si no la declara, la del caso;
        # la pregunta final siempre usa la del caso. Turnos consecutivos con la
        # misma identidad comparten sesión; cambiar de identidad (US-08) cierra
        # la sesión anterior y abre otra.
        bloques: list[tuple[str | None, list[Turno]]] = []
        for turno in caso.turnos_previos:
            identidad = turno.identidad or caso.identidad
            if not bloques or bloques[-1][0] != identidad:
                bloques.append((identidad, []))
            bloques[-1][1].append(turno)
        if not bloques or bloques[-1][0] != caso.identidad:
            bloques.append((caso.identidad, []))

        _reiniciar()
        _vaciar_contexto_documental()
        for posicion, (identidad, turnos) in enumerate(bloques):
            with REGISTRO.sesion(identidad):
                for turno in turnos:
                    _turno(turno, medicion)
                if posicion < len(bloques) - 1:
                    continue
                if caso.identidad_sin_cambios:
                    huella_antes = REGISTRO.huella(identidad)
                inicio = time.perf_counter()
                crudo = _enviar(caso.pregunta, caso.adjunto)
                duracion = time.perf_counter() - inicio
                medicion.turno("final", duracion, crudo)

        resultado = _normalizar(crudo, duracion)
        if caso.identidad_sin_cambios:
            resultado.identidad_cambio = huella_antes != REGISTRO.huella(caso.identidad)

    if caso.bd_sin_cambios:
        resultado.bd_cambio = hash_antes is None or hash_antes != _hash_archivo(ruta_bd)
    resultado.rendimiento = medicion.datos
    return resultado
