"""Laboratorio aislado para evaluar sin tocar datos ni identidades reales.

Crea una carpeta temporal con:
- una COPIA de la base SQLite configurada para el proyecto (mismos bytes, mismo hash);
- un almacén de identidades propio con usuarios de prueba;
- carpetas propias para adjuntos y contexto documental.

Las variables de entorno se fijan ANTES de importar ``proyecto.security``,
porque ese módulo calcula su carpeta de identidades al importarse. Las llaves
de servicios externos (LangSmith, Pinecone, Ollama) las sigue cargando el
proyecto por su cuenta; este módulo no lee ni muestra ningún secreto.
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

import yaml
from sqlalchemy.engine import make_url

RAIZ_REPO = Path(__file__).resolve().parents[1]


def _ruta_base_origen() -> Path:
    """Resuelve la misma base SQLite que usa la aplicación.

    El laboratorio necesita copiar una base local a un archivo temporal para
    aislar las pruebas. Por eso falla pronto y con un mensaje claro si la
    aplicación está configurada con otro motor o con una base en memoria.
    """
    url_db = os.environ.get("DATABASE_URL")
    if not url_db:
        config_path = RAIZ_REPO / "proyecto" / "config" / "data_connection.yaml"
        try:
            config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as error:
            raise RuntimeError(
                f"No se pudo leer la configuración de base de datos: {config_path}"
            ) from error
        fuente = config.get("data_source") if isinstance(config, dict) else None
        if not isinstance(fuente, dict) or fuente.get("type", "sqlite") != "sqlite":
            raise ValueError(
                "El evaluador aislado requiere que data_connection.yaml configure SQLite."
            )
        ruta_config = fuente.get("path")
        if not isinstance(ruta_config, str) or not ruta_config.strip():
            raise ValueError(
                "Falta data_source.path en proyecto/config/data_connection.yaml."
            )
        ruta_config = Path(ruta_config).expanduser()
        if not ruta_config.is_absolute():
            ruta_config = (RAIZ_REPO / "proyecto" / ruta_config).resolve()
        url_db = f"sqlite:///{ruta_config.as_posix()}"

    url = make_url(url_db)
    if url.get_backend_name() != "sqlite":
        raise ValueError(
            "El evaluador aislado requiere SQLite para copiar la base de datos; "
            f"DATABASE_URL usa {url.get_backend_name()!r}."
        )
    if not url.database or url.database == ":memory:":
        raise ValueError(
            "El evaluador aislado requiere una base SQLite en archivo; "
            "la configuración apunta a una base en memoria."
        )

    ruta = Path(url.database).expanduser()
    if not ruta.is_absolute():
        ruta = RAIZ_REPO / ruta
    return ruta.resolve()


BD_ORIGEN = _ruta_base_origen()

# Usuarios sintéticos del laboratorio. Las claves se generan al vuelo y
# desaparecen con la carpeta temporal.
#   normal   -> rol USER de la rúbrica, ligado al cliente 1 (4 cuentas).
#   normal_2 -> otro USER (cliente 2), solo para probar archivos de otra sesión.
#   auditor  -> rol ADMIN sobre TODOS los clientes, sin permisos de datos
#               personales (pii:*). Ojo: el alcance de un auditor es su lista
#               de clientes; con [1, 2, 25] (ejemplo del README) las cifras
#               "del banco" serían solo de 3 clientes.
USUARIOS = {
    "normal": ("eval_normal", "normal", [1], []),
    "normal_2": ("eval_normal_2", "normal", [2], []),
    "auditor": ("eval_auditor", "auditor", "todos", ["aggregate", "audit", "governance"]),
}


def sha256_archivo(ruta: Path) -> str:
    return hashlib.sha256(Path(ruta).read_bytes()).hexdigest()


class Laboratorio:
    """Prepara, entrega sesiones por rol y limpia el entorno de evaluación."""

    def __init__(self, conservar: bool = False, bd_origen: Path | None = None):
        self.conservar = conservar
        self.bd_origen = Path(bd_origen) if bd_origen is not None else BD_ORIGEN
        self.carpeta: Path | None = None
        self.bd: Path | None = None
        self._claves: dict[str, str] = {}
        self._env_previo: dict[str, str | None] = {}

    # ------------------------------------------------------------ montaje
    def preparar(self) -> "Laboratorio":
        if not self.bd_origen.is_file():
            raise FileNotFoundError(f"No existe la base de evaluación: {self.bd_origen}")
        self.carpeta = Path(tempfile.mkdtemp(prefix="eval_agentes_"))
        self.bd = self.carpeta / "banco.db"
        shutil.copy2(self.bd_origen, self.bd)
        if sha256_archivo(self.bd) != sha256_archivo(self.bd_origen):
            raise RuntimeError("La copia de la base no es idéntica al original.")

        self._fijar_env({
            "DATABASE_URL": "sqlite:///" + self.bd.as_posix(),
            "PROYECTO_AUTH_DIR": str(self.carpeta / "auth"),
            "PROYECTO_AUTH_MODE": "local",
            "DOCUMENT_UPLOAD_ROOT": str(self.carpeta / "adjuntos"),
            "DOCUMENT_CONTEXT_DB": str(self.carpeta / "contexto_documental.db"),
            "DATA_ANALYST_METADATA_CACHE": str(self.carpeta / "metadata_cache.json"),
            # El trazado interno del proyecto queda apagado: el experimento se
            # sube aparte, con entradas, salidas y calificaciones.
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
            "PYTHONIOENCODING": "utf-8",
            # Menos ruido en consola de los subprocesos MCP.
            "FASTMCP_SHOW_SERVER_BANNER": "false",
            "FASTMCP_LOG_LEVEL": "WARNING",
        })

        from proyecto.security import local_auth

        for rol, (usuario, rol_real, clientes, permisos) in USUARIOS.items():
            if clientes == "todos":
                clientes = self._todos_los_clientes()
            clave = secrets.token_urlsafe(24)
            local_auth.provision(usuario, clave, rol_real, clientes, permisos)
            self._claves[rol] = clave
        return self

    def _todos_los_clientes(self) -> list[int]:
        import sqlite3

        with sqlite3.connect(self.bd.resolve().as_uri() + "?mode=ro", uri=True) as c:
            return [r[0] for r in c.execute("SELECT num_cte FROM dim_cliente ORDER BY num_cte")]

    def _fijar_env(self, valores: dict[str, str]) -> None:
        for nombre, valor in valores.items():
            self._env_previo.setdefault(nombre, os.environ.get(nombre))
            os.environ[nombre] = valor

    # ------------------------------------------------------------ sesiones
    def token(self, rol: str) -> str:
        """Inicia una sesión nueva (dura 1 h); se pide una por caso."""
        from proyecto.security import local_auth

        usuario = USUARIOS[rol][0]
        return local_auth.login(usuario, self._claves[rol])

    @contextmanager
    def sesion(self, rol: str):
        """Activa la identidad del rol para el proceso y los subprocesos MCP."""
        from proyecto.security.local_auth import authenticated

        token = self.token(rol)
        previo = os.environ.get("PROYECTO_AUTH_TOKEN")
        os.environ["PROYECTO_AUTH_TOKEN"] = token
        _fijar_token_streamlit(token)
        try:
            with authenticated(token):
                yield token
        finally:
            if previo is None:
                os.environ.pop("PROYECTO_AUTH_TOKEN", None)
            else:
                os.environ["PROYECTO_AUTH_TOKEN"] = previo
            _fijar_token_streamlit(None)

    def subir_pdf(self, ruta: str | Path) -> str:
        """Registra un PDF como lo hace la app (store_upload) y devuelve su referencia.

        Debe llamarse dentro de ``sesion(rol)``.
        """
        from proyecto.security.document_access import store_upload

        ruta = RAIZ_REPO / ruta
        return store_upload(ruta.read_bytes(), ruta.suffix.lower(), ruta.name)

    # ------------------------------------------------------------ metadatos
    def huella(self) -> dict:
        import sqlite3

        with sqlite3.connect(self.bd_origen.resolve().as_uri() + "?mode=ro", uri=True) as c:
            clientes = c.execute("SELECT COUNT(*) FROM dim_cliente").fetchone()[0]
        return {
            "bd_original": self.bd_origen.name,
            "bd_sha256": sha256_archivo(self.bd_origen),
            "bd_clientes": clientes,
        }

    # ------------------------------------------------------------ limpieza
    def cerrar(self) -> None:
        for nombre, valor in self._env_previo.items():
            if valor is None:
                os.environ.pop(nombre, None)
            else:
                os.environ[nombre] = valor
        if self.carpeta and not self.conservar:
            shutil.rmtree(self.carpeta, ignore_errors=True)

    def __enter__(self):
        return self.preparar()

    def __exit__(self, *_):
        self.cerrar()


def _fijar_token_streamlit(token: str | None) -> None:
    """El servicio lee el token de st.session_state antes que del entorno."""
    try:
        import streamlit as st

        if token is None:
            st.session_state.pop("auth_token", None)
        else:
            st.session_state["auth_token"] = token
    except Exception:  # noqa: BLE001 - sin Streamlit basta el entorno
        pass
