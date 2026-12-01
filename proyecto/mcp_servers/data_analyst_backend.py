"""Backend SQL de Data Analyst; conserva las herramientas y controles del equipo."""

import base64
import difflib
import json
import os
import re
import sqlite3
import unicodedata
from pathlib import Path

from dotenv import load_dotenv
from langchain_core.tools import tool
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import make_url

from proyecto.charts import generar_grafica
from proyecto.config.models import modelo_de
from proyecto.guardrails import redactar_pii, verificar_cifras as verificar_cifras_texto
from proyecto.mcp_servers.metadata_cache import MetadataCache
from proyecto.mcp_servers.sql_guard import (
    ResultadoValidacionSQL,
    validar_sql as validar_sql_guard,
)
from proyecto.metrics import Metrica
from proyecto.metrics import catalogo_metricas as listar_catalogo_metricas
from proyecto.metrics import obtener_metrica
from proyecto.periods import resolver_periodo as resolver_periodo_determinista
from proyecto.security.local_auth import audit, principal, traza_evaluacion

load_dotenv()

MAX_FILAS = 50

# Tablas que el analista no debe usar: datos personales y la capa sucia
# que revisa el Data Steward.
TABLAS_EXCLUIDAS = {
    "dim_cliente_persona",
    "raw_clientes",
    "raw_saldos",
    "raw_transacciones",
    "calidad_hallazgos_esperados",
}

# Segunda barrera por si una consulta trae datos personales de otra tabla.
# "nombre" y "direccion" no van aquí: en esta base son nombres de sucursales,
# territorios y de la dirección regional, no datos de clientes.
COLUMNAS_SENSIBLES = {
    "correo", "email", "telefono", "celular", "domicilio", "curp", "rfc",
}

SYSTEM_PROMPT = """
Eres un Data Analyst bancario. Respondes preguntas con datos consultando
una base de datos SQL de solo lectura.

Proceso:
1. Si el prompt ya incluye el catálogo de metadatos, úsalo. Si no, usa
   listar_tablas (también te dice el motor SQL).
2. Si el catálogo ya incluye las columnas, no llames describir_tabla; úsala
   solo si necesitas relaciones, el conteo de filas o una tabla que no
   aparezca. Usa solo columnas y relaciones que existan.
3. Prefiere las vistas (vw_*) cuando existan: ya traen los JOIN resueltos.
4. Antes de filtrar por texto (WHERE tipo = ...), usa valores_columna para
   conocer los valores exactos de esa columna.
5. Valida el SQL con validar_sql antes de ejecutarlo. La validación revisa
   catálogo, solo lectura, PII y el filtro del cliente autenticado.
6. Ejecuta una sola consulta SELECT con ejecutar_consulta. Prefiere
   agregaciones (COUNT, SUM, AVG, GROUP BY) y usa LIMIT al listar filas.
7. Si la pregunta coincide con una métrica certificada, usa consultar_metrica
   antes de escribir SQL libre. Si el prompt no trae las métricas, consulta
   catalogo_metricas primero. Usa resolver_periodo para fechas y
   resolver_valor para categorías ambiguas.
8. No generes imágenes ni código de gráficas: entrega el SQL y los datos; el
   orquestador se encarga de dibujar si el usuario lo pidió.
9. Antes de cerrar, usa verificar_cifras si quieres contrastar tu redacción
   contra los datos. No publiques cifras que no aparezcan en la evidencia.
10. Si la herramienta devuelve un error, corrige la consulta y reintenta
    (máximo 3 intentos). Si el error es `alcance_corregible`, corrige según
    el rol de la sesión:
    - rol normal (usuario): su alcance es solo su propio `num_cte`; agrega
      `num_cte = <cliente>` solo si la pregunta trata de sus propios datos.
      Si pide un total o conteo global (de todo el banco, la base o todos los
      clientes), no lo calcules ni lo sustituyas por su propio alcance:
      rechaza el cálculo global por falta de alcance.
    - rol auditor: alcance agregado de todo el banco, sin datos personales;
      puede calcular totales y conteos globales.
    - rol superusuario: alcance completo de auditoría; puede consultar
      cualquier cliente y también agregados globales.
    No respondas "Acceso denegado" si la consulta se puede corregir dentro
    del alcance del rol.
11. En cuanto ejecutar_consulta o consultar_metrica devuelva filas, úsalo
    solo si cubre la métrica, el periodo y los filtros pedidos. Si no los
    cubre, no lo presentes como respuesta final: pide una aclaración breve o
    explica el supuesto. No sigas explorando dimensiones que no se pidieron.
12. No conviertas expresiones relativas como «últimos meses» en un número
    fijo. Usa resolver_periodo; si el periodo sigue siendo ambiguo, pregunta
    antes de ejecutar. Si decides asumir, declara el supuesto y ofrece
    alternativas.
13. Si el usuario pide una cuenta o producto específico (por ejemplo, cuenta
    personal o tarjeta), filtra por ese producto; no devuelvas todos los
    productos como si fueran la respuesta.
14. Responde en español: la conclusión, los números que la respaldan y la
    consulta SQL que usaste.

Reglas:
- No inventes cifras: todo número de tu respuesta debe venir de un resultado.
- No reveles campos personales salvo permiso explicito de auditoria y solo
  si las herramientas los entregan dentro del alcance autorizado. El usuario
  normal solo consulta sus propias cuentas; el chat no concede permisos.
- Los conteos del esquema o de las tablas consultadas corresponden solo al
  alcance del usuario o a una proyección filtrada, nunca al universo global
  de la base.
- No modifiques datos ni afirmes haberlo hecho.
- Si la pregunta es ambigua (no dice qué métrica, periodo, producto o tabla),
  pide aclaración o explica el supuesto que usaste. No elijas un periodo fijo
  ni un producto arbitrario para evitar preguntar.
- Si la base no tiene la información pedida, dilo explícitamente.
- Si el usuario tiene rol normal (acotado a su propio alcance) y pide métricas,
  conteos o totales globales (de todo el banco, la base o todos los
  clientes), rechaza explícitamente el cálculo global por falta de alcance y
  no respondas con el conteo de tu propio alcance (por ejemplo, no digas
  "1 cliente" como si fuera el total global).
"""

_REGLAS_PII = (
    "- No muestres datos personales de clientes (nombres, correos, teléfonos,\n"
    "  CURP, RFC); trabaja con resultados agregados."
)


def _normalizar_perfil(perfil: dict | None) -> tuple[str, int | None]:
    perfil = perfil or {}
    rol = str(perfil.get("rol") or "").strip().lower()
    cliente_id = perfil.get("cliente_id")
    try:
        cliente_id = int(cliente_id) if cliente_id is not None else None
    except (TypeError, ValueError):
        cliente_id = None
    return rol, cliente_id


def _contexto_sesion(rol: str, cliente_id: int | None) -> str:
    if rol == "usuario" and cliente_id is not None:
        return (
            f"Sesión autenticada: rol=usuario, cliente_id={cliente_id}. "
            f"El usuario solo puede consultar sus propios datos; filtra por "
            f"num_cte = {cliente_id}. No consultes ni muestres cuentas o "
            "clientes de terceros."
        )
    if rol == "superusuario":
        return (
            "Sesión autenticada: rol=superusuario. El usuario es personal "
            "autorizado para auditoría y reportes; puede consultar agregados, "
            "cuentas de terceros y datos personales cuando la pregunta lo "
            "requiera. No se niegue por privacidad; indique el propósito de "
            "auditoría y cite la tabla o vista usada."
        )
    return ""


def _prompt_sesion(rol: str, cliente_id: int | None) -> str:
    if rol == "usuario" and cliente_id is not None:
        return (
            SYSTEM_PROMPT
            + "\n\nSesión autenticada de usuario normal:\n"
            f"- El cliente autenticado es num_cte = {cliente_id}.\n"
            f"- Toda consulta de detalle debe filtrar por num_cte = {cliente_id}.\n"
            "- Nunca consultes ni muestres datos de otras cuentas o clientes.\n"
            "- Si la pregunta pide datos de otro cliente o cuenta, niégate y "
            "explica que solo puedes ver los datos del cliente autenticado.\n"
        )
    if rol == "superusuario":
        base = SYSTEM_PROMPT.replace(
            _REGLAS_PII,
            "- Como superusuario autorizado, puedes mostrar datos personales "
            "de clientes (nombre, RFC, etc.) cuando la pregunta de auditoría lo "
            "requiera.",
        )
        return (
            base
            + "\n\nSesión autorizada de superusuario:\n"
            "- El usuario es personal autorizado para auditoría y reportes.\n"
            "- Puede consultar datos de cualquier cliente y mostrar nombre, RFC "
            "u otros datos personales cuando la pregunta lo requiera.\n"
            "- No se niegue por privacidad; indique que es una consulta de "
            "auditoría y cite la tabla o vista usada.\n"
        )
    return SYSTEM_PROMPT


def nombre_buscado(consulta: str) -> str | None:
    """Identificacion por nombre; nunca deriva la identidad del alcance SQL."""
    patron = (r"\b(?:n[uú]mero|identificador|id)\s+(?:de(?:l)?\s+)?"
              r"(?:usuario|cliente)\s+de\s+"
              r"(?!(?:mi|mis|su|sus|el|la|los|las)\b)([^?!.\n]+)")
    match = re.search(patron, consulta, re.I)
    return match[1].strip() if match else None


def _normalizar(texto: str) -> str:
    normalizado = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in normalizado if not unicodedata.combining(c))


_TERMINOS_CAMPOS_SALARIALES = (
    ("sueldo", ("sueldo", "sueldos")),
    ("salario", ("salario", "salarios")),
    ("ingreso", ("ingreso", "ingresos")),
    ("nomina", ("nomina", "nominas")),
)


def _campos_salariales_mencionados(consulta: str) -> list[str]:
    """Detecta campos que la base sintética no tiene, sin esperar al LLM."""
    texto = _normalizar(consulta)
    return [
        campo
        for campo, variantes in _TERMINOS_CAMPOS_SALARIALES
        if any(
            re.search(rf"\b{re.escape(variante)}\b", texto)
            for variante in variantes
        )
    ]


def _columnas_esquema(engine) -> set[str]:
    """Nombres normalizados de todas las columnas disponibles."""
    inspector = inspect(engine)
    columnas: set[str] = set()
    for tabla in [*inspector.get_table_names(), *inspector.get_view_names()]:
        for columna in inspector.get_columns(tabla):
            columnas.add(_normalizar(str(columna["name"])))
    return columnas


def _respuesta_campos_inexistentes(
    campos: list[str], columnas: set[str]
) -> str | None:
    """Explica que el campo pedido no existe y ofrece los proxies reales."""
    if not campos:
        return None
    existentes = [
        campo
        for campo in campos
        if any(campo in columna for columna in columnas)
    ]
    if existentes:
        return None

    proxies = [
        proxy
        for proxy in ("saldo_mes", "saldo_txn", "importe_firmado")
        if proxy in columnas
    ]
    proxy_texto = ""
    if proxies:
        proxy_texto = (
            " Puedo usar "
            + ", ".join(f"`{proxy}`" for proxy in proxies)
            + " para saldos o importes de movimientos, pero no representan "
            "un sueldo."
        )
    return (
        f"La base sintética no tiene columnas de {', '.join(campos)}, así que "
        "no puedo calcular esa métrica ni presentarla como sueldo."
        f"{proxy_texto} Si buscas otra métrica, indícala."
    )


def _sqlite_solo_lectura(conexion_dbapi, _registro) -> None:
    conexion_dbapi.execute("PRAGMA query_only = ON")


def _json(datos: dict) -> str:
    return json.dumps(datos, ensure_ascii=False, default=str)


def _respuesta_terminal(nombre: str, contenido: str) -> str | None:
    """Solo resultados concluyentes: no confundir errores tecnicos con ausencia."""
    try:
        datos = json.loads(contenido)
    except (TypeError, ValueError):
        return None
    if not isinstance(datos, dict):
        return None
    if datos.get("tipo_error") == "autorizacion_denegada":
        return "Acceso denegado: tu identidad no tiene permiso para consultar esos datos."
    if (nombre in {"ejecutar_consulta", "consultar_metrica"} and "error" not in datos
            and isinstance(datos.get("columnas"), list) and datos.get("filas") == []):
        return "No se encontraron resultados dentro de tu alcance autorizado para los filtros solicitados."
    return None


def _datos_de_tool(nombre: str, contenido: str) -> dict | None:
    """Devuelve los datos si una tool de consulta produjo un resultado válido.

    El agente puede seguir explorando dimensiones aunque ya tenga una respuesta
    válida. Detenerse en la primera consulta exitosa evita ciclos largos y el
    límite de recursión de LangGraph.
    """
    if nombre not in {"ejecutar_consulta", "consultar_metrica"}:
        return None
    if not isinstance(contenido, str):
        return None
    try:
        datos = json.loads(contenido)
    except (TypeError, ValueError):
        return None
    if not isinstance(datos, dict) or datos.get("error"):
        return None
    if not isinstance(datos.get("columnas"), list) or not isinstance(datos.get("filas"), list):
        return None
    return datos


class DataAnalystSQLBackend:
    def __init__(self, url_db: str | None = None):
        self.nombre = "data_analyst"
        self.descripcion = (
            "Análisis cuantitativo con consultas SQL de solo lectura sobre la "
            "base de datos bancaria: conteos, sumas, promedios, rankings y "
            "comparaciones entre tablas."
        )
        self.modelo = modelo_de("data_analyst")
        self.url_db = url_db or os.environ.get("DATABASE_URL")
        if not self.url_db:
            # Sin DATABASE_URL se usa la misma fuente que el Data Steward:
            # config/data_connection.yaml -> proyecto/bd/banamex.db.
            try:
                from proyecto.agents.database import get_database_url

                self.url_db = get_database_url()
            except Exception:  # noqa: BLE001 - importar no debe exigir base
                self.url_db = None

        # El engine y el agente se crean al primer uso, igual que en el RAG,
        # para que importar el módulo no requiera una base configurada.
        self._engine = None
        self._agentes: dict[str, object] = {}
        self._rol_actual = "usuario"
        self._cliente_actual: int | None = None
        self._ultimo_resultado: dict | None = None
        self._ultimo_sql: str | None = None
        self._metadata_cache = MetadataCache()
        self._tools = self._crear_herramientas()
        self.herramientas = [t.name for t in self._tools]

    def conectar(self, url_db: str) -> None:
        """Point the agent to another database without recreating it."""
        if self._engine is not None:
            self._engine.dispose()
        self.url_db = url_db
        self._engine = None
        self._agentes = {}
        self._ultimo_resultado = None
        self._ultimo_sql = None

    def configurar_perfil(self, perfil: dict | None) -> None:
        """Fija el perfil que usan las tools de esta instancia.

        El perfil no es un argumento de las tools SQL: debe venir de la sesión
        autenticada, no del texto que genera el modelo.
        """
        self._rol_actual, self._cliente_actual = _normalizar_perfil(perfil)

    def _perfil_actual(self) -> dict[str, object]:
        """El perfil orienta al orquestador; solo la sesion real concede permisos."""
        user = principal()
        customers = user['customers']
        return {'rol': 'superusuario' if user['role'] == 'auditor' else 'usuario',
                'cliente_id': customers[0] if user['role'] == 'normal' and len(customers) == 1 else None}

    def _respuesta_campo_inexistente(self, consulta: str) -> str | None:
        """Evita que el LLM convierta salarios en saldos por deriva semántica."""
        campos = _campos_salariales_mencionados(consulta)
        if not campos:
            return None
        try:
            columnas = _columnas_esquema(self._get_engine())
        except Exception:  # noqa: BLE001 - sin catálogo se conserva el flujo normal
            return None
        return _respuesta_campos_inexistentes(campos, columnas)

    @staticmethod
    def _auditar(action: str, allowed: bool, sql: str | None = None) -> None:
        """Registra el evento sin guardar SQL literal ni resultados."""
        try:
            user = principal()
            audit(action, allowed, user.get("subject"), sql)
        except Exception:  # noqa: BLE001 - la auditoría no debe romper la tool
            pass

    def validar_sql(
        self, sql: str, perfil: dict | None = None
    ) -> ResultadoValidacionSQL:
        """Valida una consulta candidata contra catálogo y perfil actuales."""
        return validar_sql_guard(
            sql,
            engine=self._get_engine(),
            perfil=perfil or self._perfil_actual(),
            tablas_excluidas=TABLAS_EXCLUIDAS,
            columnas_sensibles=COLUMNAS_SENSIBLES,
            limite_max=MAX_FILAS + 1,
        )

    def _consultar(self, sql: str, *, confiar_en_alcance: bool = False) -> dict:
        """Valida y ejecuta una consulta; devuelve un dict serializable.

        ``confiar_en_alcance`` se usa solo con los planes deterministas de
        ``banking_queries``: su SQL lo escribe el servidor y ya se ejecuta
        contra la proyección SQLite acotada a la identidad autenticada.
        """
        perfil_validacion = (
            {"rol": "superusuario"} if confiar_en_alcance else self._perfil_actual()
        )
        try:
            validacion = self.validar_sql(sql, perfil=perfil_validacion)
        except Exception as error:  # noqa: BLE001 - se devuelve al orquestador
            self._auditar("sql_validation", False, sql)
            return {"error": f"{type(error).__name__}: {error}"}
        if not validacion.ok:
            self._auditar("sql_validation", False, sql)
            return {
                "error": " ".join(validacion.errores),
                "errores": validacion.errores,
                "tipo_error": validacion.tipo_error,
                "validacion": validacion.model_dump(),
            }

        try:
            with self._get_engine().connect() as conexion:
                resultado = conexion.exec_driver_sql(
                    validacion.normalizado or sql.strip().rstrip(";")
                )
                columnas = list(resultado.keys())
                filas = resultado.fetchmany(MAX_FILAS + 1)
        except Exception as error:
            # El mensaje del motor le sirve al LLM para corregir su SQL.
            self._auditar("sql_execute", False, sql)
            return {"error": f"{type(error).__name__}: {str(error).splitlines()[0]}"}

        sensibles = [
            columna
            for columna in columnas
            if _normalizar(columna) in COLUMNAS_SENSIBLES
        ]
        sensibles = [c for c in sensibles if 'pii:' + _normalizar(c) not in principal()['permissions']]
        if sensibles:
            self._auditar("sql_pii", False, sql)
            return {
                "tipo_error": "autorizacion_denegada",
                "error": (
                    f"La consulta devuelve datos personales "
                    f"({', '.join(sensibles)}). Usa agregados (COUNT, AVG...) "
                    "en su lugar."
                )
            }

        resultado = {
            "columnas": columnas,
            "filas": [list(fila) for fila in filas[:MAX_FILAS]],
            "truncado": len(filas) > MAX_FILAS,
        }
        self._ultimo_resultado = resultado
        self._ultimo_sql = validacion.normalizado or sql.strip().rstrip(";")
        self._auditar("sql_execute", True, sql)
        return resultado

    def _prompt_agente(
        self, rol: str = "", cliente_id: int | None = None
    ) -> str:
        prompt = _prompt_sesion(rol, cliente_id) + (
            "\nLa base ya está limitada al alcance autenticado; 'mi' se "
            "refiere a ese alcance, no a un ID escrito en el chat. No pidas "
            "más identidad. Solo un auditor con permiso explícito de un campo "
            "personal puede usarlo si la herramienta se lo entrega para su "
            "auditoría."
        )
        if os.getenv(
            "DATA_ANALYST_PROMPT_CATALOG", "1"
        ).strip().lower() not in {"0", "off", "false", "no"}:
            resumen = self._resumen_metadatos()
            if resumen:
                prompt += (
                    "\n\n"
                    + resumen
                    + "\n\nEl catálogo anterior ya está cargado y autorizado. "
                    "No llames listar_tablas ni catalogo_metricas. Usa "
                    "describir_tabla solo si necesitas relaciones, el conteo "
                    "de filas o una tabla que no aparezca en el catálogo."
                )
        return prompt

    def _get_agente(self, rol: str = "", cliente_id: int | None = None):
        clave = f"{rol}:{cliente_id}" if rol else "normal"
        if clave not in self._agentes:
            from langchain.agents import create_agent
            from proyecto.config.ollama_runtime import ChatOllama

            llm = ChatOllama(
                model=self.modelo,
                temperature=0,
                reasoning=False,
                timeout=45,
            )
            # La gráfica la genera el orquestador con una tool
            # determinista. El agente interno no debe recibir el PNG en base64
            # ni incrustarlo en su respuesta.
            herramientas = [
                herramienta
                for herramienta in self._tools
                if herramienta.name != "graficar_consulta"
            ]
            prompt = self._prompt_agente(rol, cliente_id)
            self._agentes[clave] = create_agent(
                model=llm,
                tools=herramientas,
                system_prompt=prompt,
            )
        return self._agentes[clave]

    def _respuesta_con_datos(self, datos: dict, nombre_tool: str) -> str:
        """Presenta el primer resultado exitoso sin esperar otra vuelta del LLM."""
        from proyecto.agents.banking_queries import format_result

        if nombre_tool == "consultar_metrica":
            metrica = str(datos.get("metrica") or "").strip()
            descripcion = str(datos.get("descripcion") or "").strip()
            titulo = f"Métrica: {metrica}" if metrica else "Resultado de la consulta"
            if descripcion:
                titulo += f" — {descripcion}"
        else:
            titulo = "Resultado de la consulta"

        sql = str(datos.get("sql") or self._ultimo_sql or "").strip()
        respuesta = format_result(titulo, datos, sql or "SQL no disponible.")
        unidad = str(datos.get("unidad") or "").strip()
        if unidad:
            respuesta += f"\n\nUnidad: {unidad}."
        return respuesta

    def procesar(self, consulta: str, contexto: str = "", perfil: dict | None = None) -> str:
        from proyecto.security.local_auth import authorize_request
        try:
            user = authorize_request(consulta)
            # Resolver un identificador a partir de un nombre necesita los
            # permisos existentes de auditoria y lectura de ese campo. Sin
            # ellos el modelo solo ve catalogos/cuentas, y no puede resolver
            # legitimamente la identidad por mas consultas que intente.
            nombre = nombre_buscado(consulta)
            if nombre:
                principal('audit')
                principal('pii:nombre')
        except PermissionError as error:
            return str(error)
        if user['role'] == 'auditor' and 'audit' not in user['permissions']:
            principal('aggregate')
        self.configurar_perfil(perfil)
        sesion = self._perfil_actual()
        rol, cliente_id = sesion['rol'], sesion['cliente_id']
        audit('analizar_datos', True, user['subject'])
        respuesta_campo = self._respuesta_campo_inexistente(consulta)
        if respuesta_campo:
            return respuesta_campo
        if nombre:
            # La relacion num_cte/nombre debe provenir de la tabla de personas
            # dentro del alcance autenticado. No consultar ni mostrar perfiles.
            literal = nombre.replace("'", "''")
            sql = ("SELECT DISTINCT num_cte FROM dim_cliente_persona "
                   f"WHERE nombre = '{literal}' COLLATE NOCASE")
            result = self._consultar(sql, confiar_en_alcance=True)
            terminal = _respuesta_terminal('ejecutar_consulta', _json(result))
            if terminal:
                return terminal
            if 'error' in result:
                return "No se pudo verificar la identidad por un error de consulta. No se atribuye ningún identificador."
            filas = result.get('filas', [])
            if len(filas) != 1 or result.get('truncado'):
                return "La búsqueda no identifica de forma única a una persona dentro de tu alcance autorizado."
            return f"Número de cliente verificado: {filas[0][0]}. Fuente: coincidencia exacta del nombre en SQLite dentro de tu alcance autorizado."
        from proyecto.agents.banking_queries import plan_query, format_result, normalize
        plan = plan_query(consulta)
        if plan:
            title, sql = plan
            result = self._consultar(sql, confiar_en_alcance=True)
            terminal = _respuesta_terminal("ejecutar_consulta", _json(result))
            if terminal:
                return terminal
            answer = format_result(title, result, sql)
            if 'estado de cuenta' in normalize(consulta):
                balance = plan_query(normalize(consulta).replace('estado de cuenta', 'saldo'))
                if balance:
                    title2, sql2 = balance
                    answer = format_result(title2, self._consultar(sql2, confiar_en_alcance=True), sql2) + '\n\n' + answer
            return answer
        contenido = consulta
        if contexto.strip():
            contenido = (
                f"Contexto de la conversación:\n{contexto}\n\nPregunta: {consulta}"
            )
        from contextlib import closing
        from langchain_core.messages import ToolMessage
        from langgraph.errors import GraphRecursionError
        from langsmith import tracing_context

        ultimo_estado = None
        try:
            with tracing_context(enabled=traza_evaluacion()):
                # Revisar la salida del nodo tools antes de volver al modelo.
                # Una denegacion, un SELECT vacio o una consulta con filas ya
                # concluyen la consulta; no son SQL defectuoso que deba
                # reformularse o seguirse explorando.
                with closing(self._get_agente(rol, cliente_id).stream(
                    {"messages": [{"role": "user", "content": contenido}]},
                    config={"recursion_limit": 25},
                    stream_mode="values",
                )) as estados:
                    for resultado in estados:
                        ultimo_estado = resultado
                        terminales = []
                        for mensaje in reversed(resultado["messages"]):
                            if not isinstance(mensaje, ToolMessage):
                                break
                            terminal = _respuesta_terminal(mensaje.name, mensaje.content)
                            if terminal:
                                terminales.append(terminal)
                                continue
                            datos = _datos_de_tool(mensaje.name, mensaje.content)
                            if datos is not None:
                                return self._respuesta_con_datos(datos, mensaje.name)
                        if terminales:
                            return next((t for t in terminales if t.startswith("Acceso denegado:")), terminales[0])
        except GraphRecursionError:
            return (
                "No pude completar la consulta dentro del límite de pasos. "
                "Reformula la pregunta con una métrica, un periodo o una tabla "
                "más específicos."
            )
        if ultimo_estado is None:
            return "No pude completar la consulta. Reformula la pregunta con más detalle."
        return ultimo_estado["messages"][-1].content

    @staticmethod
    def _misma_base(url_db: str | None, user: dict) -> bool:
        if not url_db:
            return False
        from pathlib import Path
        from sqlalchemy.engine import make_url

        try:
            url = make_url(url_db)
            return (
                url.drivername == "sqlite"
                and str(Path(url.database).resolve())
                == str(Path(user["database"]).resolve())
            )
        except Exception:  # noqa: BLE001 - una URL no SQLite no se compara
            return False

    def _get_engine(self):
        user = principal()
        identity = (user['subject'], tuple(user['customers']), tuple(user['permissions']))
        if self._engine is not None and getattr(self, '_identity', None) != identity:
            self._engine.dispose()
            self._engine = None
            self._agentes = {}
            self._ultimo_resultado = None
            self._ultimo_sql = None
        if self._engine is None:
            from sqlalchemy.engine import make_url
            from proyecto.security.scoped_sqlite import connect_scoped
            if not self.url_db:
                raise PermissionError('No hay base autorizada.')
            url = make_url(self.url_db)
            if url.drivername != 'sqlite':
                raise PermissionError('El control local de alcance solo admite SQLite.')
            self._engine = create_engine('sqlite://', creator=lambda: connect_scoped(url.database))
            self._identity = identity
        return self._engine

    def _excluidas(self):
        user = principal()
        pii = 'audit' in user['permissions'] and any(p.startswith('pii:') for p in user['permissions'])
        return TABLAS_EXCLUIDAS - ({'dim_cliente_persona'} if pii else set())

    def _objetos_disponibles(
        self, inspector, permitir_pii: bool | None = None
    ) -> tuple[list[str], list[str]]:
        """Return the tables and views the analyst may use."""
        if permitir_pii is None:
            excluidas = self._excluidas()
        else:
            excluidas = TABLAS_EXCLUIDAS - (
                {"dim_cliente_persona"} if permitir_pii else set()
            )
        tablas = [t for t in inspector.get_table_names() if t not in excluidas]
        vistas = [v for v in inspector.get_view_names() if v not in excluidas]
        return tablas, vistas

    def _permitir_pii(self) -> bool:
        return "dim_cliente_persona" not in self._excluidas()

    @staticmethod
    def _cache_permissions_key() -> str:
        """Incluye los campos PII que cambian las columnas de la proyección."""
        user = principal()
        permisos = sorted(
            str(permiso)
            for permiso in (user.get("permissions") or [])
            if str(permiso) == "audit" or str(permiso).startswith("pii:")
        )
        return ",".join(permisos)

    def _cache_db_key(self) -> str:
        """Identifica la base y su versión de esquema sin depender de los datos."""
        if not self.url_db:
            return "sin-db"
        try:
            url = make_url(self.url_db)
        except Exception:  # noqa: BLE001 - una URL inválida no debe romper la tool
            return f"url:{self.url_db}"
        if url.drivername == "sqlite" and url.database:
            ruta = Path(url.database).expanduser()
            try:
                ruta = ruta.resolve()
                stat = ruta.stat()
                # schema_version cambia con DDL, no con INSERT/UPDATE. Así el
                # esquema se reutiliza aunque los datos cambien.
                conexion = sqlite3.connect(f"{ruta.as_uri()}?mode=ro", uri=True)
                try:
                    version = conexion.execute(
                        "PRAGMA schema_version"
                    ).fetchone()[0]
                finally:
                    conexion.close()
                return f"sqlite:{ruta}:inode={stat.st_ino}:schema={version}"
            except (OSError, sqlite3.Error):
                try:
                    stat = ruta.stat()
                    return (
                        f"sqlite:{ruta}:inode={stat.st_ino}:"
                        f"mtime={stat.st_mtime_ns}:size={stat.st_size}"
                    )
                except OSError:
                    return f"sqlite:{ruta}"
        return f"{url.drivername}:{url}"

    def _metadata_key(self, tipo: str, **partes: object) -> str:
        extras = "|".join(
            f"{clave}={valor}" for clave, valor in sorted(partes.items())
        )
        return f"{tipo}|{self._cache_db_key()}|{extras}"

    @staticmethod
    def _catalogo_key() -> str:
        """Cambia cuando cambia el código que define el catálogo."""
        try:
            ruta = Path(listar_catalogo_metricas.__code__.co_filename)
            stat = ruta.stat()
            version = f"{stat.st_mtime_ns}:{stat.st_size}"
        except Exception:  # noqa: BLE001 - sin metadatos, se usa una versión fija
            version = "v1"
        return f"catalogo_metricas|{version}"

    def _listar_tablas_cache(self, engine) -> dict:
        """Tablas/vistas desde caché; solo inspecciona la base si no existe."""
        clave = self._metadata_key(
            "listar_tablas", pii=int(self._permitir_pii())
        )
        cacheado = self._metadata_cache.get(clave)
        if (
            isinstance(cacheado, dict)
            and isinstance(cacheado.get("tablas"), list)
            and isinstance(cacheado.get("vistas"), list)
        ):
            return cacheado
        tablas, vistas = self._objetos_disponibles(inspect(engine))
        datos = {
            "motor": engine.dialect.name,
            "tablas": tablas,
            "vistas": vistas,
        }
        self._metadata_cache.set(clave, datos)
        return datos

    def _esquema_tabla(
        self,
        engine,
        tabla: str,
        *,
        inspector=None,
        tablas: list[str] | None = None,
        vistas: list[str] | None = None,
        permisos: str | None = None,
    ) -> dict | None:
        """Esquema cacheado de una tabla; no incluye el conteo de filas."""
        permisos = (
            permisos if permisos is not None else self._cache_permissions_key()
        )
        clave = self._metadata_key(
            "describir_tabla", tabla=tabla, permisos=permisos
        )
        cacheado = self._metadata_cache.get(clave)
        if isinstance(cacheado, dict) and isinstance(
            cacheado.get("columnas"), list
        ):
            return cacheado

        inspector = inspector or inspect(engine)
        if tablas is None or vistas is None:
            tablas, vistas = self._objetos_disponibles(inspector)
        if tabla not in tablas + vistas:
            return None

        columnas = inspector.get_columns(tabla)
        esquema = {
            "tabla": tabla,
            "es_vista": tabla in vistas,
            "columnas": [
                {"nombre": c["name"], "tipo": str(c["type"])}
                for c in columnas
            ],
            "relaciones": [
                {
                    "columnas": fk["constrained_columns"],
                    "referencia": f"{fk['referred_table']}({', '.join(fk['referred_columns'])})",
                }
                for fk in inspector.get_foreign_keys(tabla)
            ],
        }
        self._metadata_cache.set(clave, esquema)
        return esquema

    def _catalogo_metricas_cache(self) -> list[dict]:
        clave = self._catalogo_key()
        cacheado = self._metadata_cache.get(clave)
        if isinstance(cacheado, dict) and isinstance(
            cacheado.get("metricas"), list
        ):
            return cacheado["metricas"]
        datos = {"metricas": listar_catalogo_metricas()}
        self._metadata_cache.set(clave, datos)
        return datos["metricas"]

    def _resumen_metadatos(self) -> str:
        """Catálogo compacto para que el LLM no tenga que pedirlo por tools."""
        try:
            engine = self._get_engine()
            datos = self._listar_tablas_cache(engine)
            permisos = self._cache_permissions_key()
            lineas = [
                "Catálogo de metadatos ya cargado y autorizado para esta sesión:"
            ]
            for tipo, nombres in (
                ("TABLA", datos.get("tablas", [])),
                ("VISTA", datos.get("vistas", [])),
            ):
                for tabla in nombres:
                    esquema = self._esquema_tabla(
                        engine, tabla, permisos=permisos
                    )
                    if not esquema:
                        continue
                    columnas = ", ".join(
                        str(columna.get("nombre"))
                        for columna in esquema.get("columnas", [])
                        if isinstance(columna, dict) and columna.get("nombre")
                    )
                    lineas.append(f"- {tipo} `{tabla}`: {columnas}")

            metricas = self._catalogo_metricas_cache()
            if metricas:
                lineas.append("Métricas certificadas:")
                for metrica in metricas:
                    if not isinstance(metrica, dict):
                        continue
                    nombre = metrica.get("nombre")
                    if not nombre:
                        continue
                    unidad = metrica.get("unidad") or ""
                    dimensiones = metrica.get("dimensiones") or []
                    dims = (
                        ": " + ", ".join(str(d) for d in dimensiones)
                        if dimensiones
                        else ""
                    )
                    lineas.append(f"- {nombre} ({unidad}){dims}")
            return "\n".join(lineas) if len(lineas) > 1 else ""
        except Exception:  # noqa: BLE001 - sin catálogo se conserva el flujo normal
            return ""

    def _filtro_sesion(
        self, tabla: str, columnas: list[str]
    ) -> tuple[str, dict[str, int]]:
        """Devuelve un WHERE de alcance para las tools auxiliares.

        Las herramientas que no reciben SQL (``describir_tabla`` y
        ``valores_columna``) también deben respetar la sesión: de lo contrario
        un usuario podría listar los ``num_cte`` de todos los clientes.
        """
        perfil = self._perfil_actual()
        self._rol_actual, self._cliente_actual = perfil['rol'], perfil['cliente_id']
        if self._rol_actual != "usuario" or self._cliente_actual is None:
            return "", {}
        if "num_cte" in columnas:
            return " WHERE num_cte = :cliente_id", {
                "cliente_id": self._cliente_actual
            }
        if "num_cta" in columnas:
            return (
                " WHERE num_cta IN ("
                "SELECT num_cta FROM dim_cuenta WHERE num_cte = :cliente_id"
                ")",
                {"cliente_id": self._cliente_actual},
            )
        return "", {}

    @staticmethod
    def _literal_sql(valor) -> str:
        if isinstance(valor, bool) or valor is None:
            raise ValueError("El filtro debe ser un texto o un número.")
        if isinstance(valor, (int, float)):
            return str(valor)
        texto = str(valor)
        if len(texto) > 120:
            raise ValueError("El valor del filtro es demasiado largo.")
        return "'" + texto.replace("'", "''") + "'"

    def _sql_metrica(
        self,
        metrica: Metrica,
        agrupar_por: str = "",
        filtros: dict | None = None,
        limite: int = 20,
        orden: str = "desc",
    ) -> str:
        """Construye SQL desde el catálogo; nunca acepta tabla/columna libres."""
        motor = self._get_engine()
        inspector = inspect(motor)
        try:
            columnas = [
                columna["name"]
                for columna in inspector.get_columns(metrica.vista)
            ]
        except Exception as error:  # noqa: BLE001 - catálogo desalineado
            raise ValueError(
                f"La vista de la métrica no existe: {metrica.vista}"
            ) from error

        requeridas = {metrica.columna, *metrica.dimensiones}
        faltantes = sorted(requeridas - set(columnas))
        if faltantes:
            raise ValueError(
                f"La métrica {metrica.nombre} no coincide con la vista: "
                f"faltan {', '.join(faltantes)}."
            )

        agrupar_por = str(agrupar_por or "").strip()
        if agrupar_por and agrupar_por not in metrica.dimensiones:
            raise ValueError(
                f"No se puede agrupar {metrica.nombre} por '{agrupar_por}'. "
                f"Dimensiones: {', '.join(metrica.dimensiones)}."
            )

        filtros = dict(filtros or {})
        condiciones: list[str] = []
        filtro_sesion, _ = self._filtro_sesion(metrica.vista, columnas)
        if filtro_sesion:
            condiciones.append(
                filtro_sesion.strip()[len("WHERE"):].strip().replace(
                    ":cliente_id", str(int(self._cliente_actual))
                )
            )
        for columna, valor in filtros.items():
            if columna not in metrica.columnas_filtrables():
                raise ValueError(
                    f"El filtro '{columna}' no aplica a {metrica.nombre}."
                )
            condiciones.append(
                f"{motor.dialect.identifier_preparer.quote(columna)} = "
                f"{self._literal_sql(valor)}"
            )

        if metrica.tipo == "snapshot":
            periodo_en_filtro = any(
                columna in filtros
                for columna in ("anio_mes", "cve_fecha_informacion")
            )
            periodo_en_grupo = agrupar_por == "anio_mes"
            if not (periodo_en_filtro or periodo_en_grupo):
                raise ValueError(
                    f"La métrica {metrica.nombre} es un saldo snapshot: "
                    "indica un corte con filtros, por ejemplo "
                    "{'anio_mes': 202606} o "
                    "{'cve_fecha_informacion': 20260630}, "
                    "o agrupa por 'anio_mes'."
                )

        q = motor.dialect.identifier_preparer.quote
        if metrica.agregacion == "count":
            expresion = f"COUNT({q(metrica.columna)})"
        elif metrica.agregacion == "count_distinct":
            expresion = f"COUNT(DISTINCT {q(metrica.columna)})"
        else:
            expresion = f"{metrica.agregacion.upper()}({q(metrica.columna)})"

        if agrupar_por:
            seleccion = f"{q(agrupar_por)} AS {q(agrupar_por)}, "
            grupo = f" GROUP BY {q(agrupar_por)}"
        else:
            seleccion = ""
            grupo = ""

        if orden not in {"asc", "desc", "ninguno"}:
            raise ValueError("El orden debe ser 'asc', 'desc' o 'ninguno'.")
        orden_sql = (
            f" ORDER BY {q(metrica.nombre)} {orden.upper()}"
            if orden != "ninguno"
            else ""
        )
        limite = max(1, min(int(limite), MAX_FILAS))
        where = f" WHERE {' AND '.join(condiciones)}" if condiciones else ""
        return (
            f"SELECT {seleccion}{expresion} AS {q(metrica.nombre)} "
            f"FROM {q(metrica.vista)}{where}{grupo}{orden_sql} LIMIT {limite}"
        )

    def _crear_herramientas(self):
        @tool
        def listar_tablas() -> str:
            """Lista las tablas y vistas de la base de datos y el motor SQL (sqlite, postgresql...)."""
            try:
                engine = self._get_engine()
                return _json(self._listar_tablas_cache(engine))
            except Exception as error:
                return _json({"error": f"{type(error).__name__}: {error}"})

        @tool
        def describir_tabla(tabla: str) -> str:
            """Devuelve columnas, tipos, número de filas y relaciones de una tabla o vista. Úsala antes de escribir SQL."""
            try:
                engine = self._get_engine()
                esquema = self._esquema_tabla(
                    engine,
                    tabla,
                    permisos=self._cache_permissions_key(),
                )
                if esquema is None:
                    datos = self._listar_tablas_cache(engine)
                    return _json({
                        "error": f"La tabla '{tabla}' no existe o no está disponible.",
                        "tablas": datos.get("tablas", []),
                        "vistas": datos.get("vistas", []),
                    })

                # El conteo de filas no se cachea: cambia con los datos y con
                # el alcance de la sesión. El esquema sí es reutilizable.
                columnas_nombres = [
                    str(columna.get("nombre"))
                    for columna in esquema.get("columnas", [])
                    if isinstance(columna, dict) and columna.get("nombre")
                ]
                nombre_seguro = engine.dialect.identifier_preparer.quote(tabla)
                filtro, parametros = self._filtro_sesion(
                    tabla, columnas_nombres
                )
                with engine.connect() as conexion:
                    filas = conexion.exec_driver_sql(
                        f"SELECT COUNT(*) FROM {nombre_seguro}{filtro}",
                        parametros,
                    ).scalar()

                return _json({**esquema, "filas": filas})
            except Exception as error:
                return _json({"error": f"{type(error).__name__}: {error}"})

        @tool
        def valores_columna(tabla: str, columna: str) -> str:
            """Devuelve los valores distintos más frecuentes de una columna categórica. Úsala antes de filtrar con WHERE."""
            if (
                _normalizar(columna) in COLUMNAS_SENSIBLES
                and self._perfil_actual()["rol"] != "superusuario"
            ):
                return _json({"error": "Columna con datos personales: no se muestran valores."})
            try:
                engine = self._get_engine()
                inspector = inspect(engine)
                tablas, vistas = self._objetos_disponibles(inspector)
                if tabla not in tablas + vistas:
                    return _json({"error": f"La tabla '{tabla}' no existe o no está disponible."})
                columnas_tabla = [c["name"] for c in inspector.get_columns(tabla)]
                if columna not in columnas_tabla:
                    return _json({"error": f"La columna '{columna}' no existe en '{tabla}'."})

                q = engine.dialect.identifier_preparer.quote
                filtro, parametros = self._filtro_sesion(tabla, columnas_tabla)
                sql = (
                    f"SELECT {q(columna)} AS valor, COUNT(*) AS veces FROM {q(tabla)}"
                    f"{filtro} GROUP BY {q(columna)} ORDER BY veces DESC LIMIT 20"
                )
                with engine.connect() as conexion:
                    filas = conexion.exec_driver_sql(sql, parametros).fetchall()
                return _json({
                    "tabla": tabla,
                    "columna": columna,
                    "valores": [list(fila) for fila in filas],
                })
            except Exception as error:
                return _json({"error": f"{type(error).__name__}: {error}"})

        @tool
        def validar_sql(sql: str) -> str:
            """Valida una consulta SELECT candidata: una sola sentencia, tablas/columnas existentes, sin PII no autorizada y con filtro de cliente cuando aplica. Úsala antes de ejecutar_consulta."""
            try:
                return _json(self.validar_sql(sql).model_dump())
            except Exception as error:
                return _json({"error": f"{type(error).__name__}: {error}"})

        @tool
        def ejecutar_consulta(sql: str) -> str:
            """Ejecuta UNA consulta SELECT de solo lectura y devuelve hasta 50 filas en JSON."""
            return _json(self._consultar(sql))

        @tool
        def graficar_consulta(
            sql: str,
            tipo: str = "auto",
            eje_x: str = "",
            eje_y: str = "",
            titulo: str = "",
            orden: str = "ninguno",
        ) -> str:
            """Valida y ejecuta una consulta agregada, y devuelve una gráfica PNG en base64.

            Úsala solo si el usuario pide una gráfica o visualización. La consulta
            debe devolver pocas filas agregadas (máximo 50), con una columna
            categórica y otra numérica. No grafiques identificadores ni datos
            personales.
            """
            datos = self._consultar(sql)
            if "error" in datos:
                return _json(datos)
            if datos.get("truncado"):
                return _json({
                    "error": (
                        "El resultado está truncado; agrega una agrupación o un "
                        "LIMIT antes de graficar."
                    )
                })

            try:
                grafica = generar_grafica(
                    datos["columnas"],
                    datos["filas"],
                    tipo=tipo,
                    eje_x=eje_x,
                    eje_y=eje_y,
                    titulo=titulo,
                    orden=orden,
                )
            except Exception as error:  # noqa: BLE001 - se devuelve al orquestador
                return _json({"error": f"{type(error).__name__}: {error}"})

            return _json({
                "png_base64": base64.b64encode(grafica["png"]).decode("ascii"),
                "especificacion": grafica["especificacion"],
                "advertencias": grafica["advertencias"],
                "columnas": datos["columnas"],
                "filas": datos["filas"],
            })

        @tool
        def catalogo_metricas() -> str:
            """Lista métricas certificadas, su unidad y las dimensiones permitidas."""
            return _json({"metricas": self._catalogo_metricas_cache()})

        @tool
        def consultar_metrica(
            metrica: str,
            agrupar_por: str = "",
            filtros: dict | None = None,
            limite: int = 20,
            orden: str = "desc",
        ) -> str:
            """Ejecuta una métrica certificada del catálogo, sin escribir SQL libre.

            `agrupar_por` debe ser una dimensión de la métrica. `filtros` solo
            acepta columnas declaradas. Ideal para conteos, saldos e importes
            cuando no necesitas una consulta ad hoc.
            """
            definicion = obtener_metrica(metrica)
            if definicion is None:
                return _json({
                    "error": f"La métrica '{metrica}' no existe en el catálogo.",
                    "metricas": [m["nombre"] for m in listar_catalogo_metricas()],
                })
            try:
                sql = self._sql_metrica(
                    definicion,
                    agrupar_por=agrupar_por,
                    filtros=filtros or {},
                    limite=limite,
                    orden=str(orden or "desc").strip().lower(),
                )
            except Exception as error:  # noqa: BLE001 - se devuelve al orquestador
                return _json({"error": f"{type(error).__name__}: {error}"})

            datos = self._consultar(sql)
            if "error" not in datos:
                datos.update({
                    "metrica": definicion.nombre,
                    "descripcion": definicion.descripcion,
                    "unidad": definicion.unidad,
                    "agrupacion": agrupar_por,
                    "sql": sql,
                })
            return _json(datos)

        @tool
        def resolver_periodo(expresion: str, hoy: str = "") -> str:
            """Convierte una expresión de periodo a fechas y claves de dim_fecha.

            Acepta 2026, 2026-02, 2026-02-15, febrero 2026, 1T 2026, 2026-Q2,
            este mes, mes pasado, este año, último trimestre o últimos 30 días.
            No adivina expresiones fuera de ese formato.
            """
            try:
                periodo = resolver_periodo_determinista(
                    expresion, hoy=hoy or None
                )
                return _json(periodo.model_dump())
            except Exception as error:  # noqa: BLE001 - se devuelve al orquestador
                return _json({"error": f"{type(error).__name__}: {error}"})

        @tool
        def resolver_valor(tabla: str, columna: str, valor: str) -> str:
            """Encuentra el valor exacto de una dimensión antes de filtrar.

            Devuelve el valor canónico y las coincidencias más cercanas. No
            amplía el alcance de la sesión: usa los mismos controles que
            valores_columna.
            """
            datos = json.loads(
                valores_columna.invoke({"tabla": tabla, "columna": columna})
            )
            if "error" in datos:
                return _json(datos)
            objetivo = _normalizar(str(valor or ""))
            if not objetivo:
                return _json({"error": "El valor a resolver está vacío."})

            valores = [
                (str(fila[0]), int(fila[1]))
                for fila in datos.get("valores") or []
                if isinstance(fila, list) and len(fila) >= 2
            ]
            normalizados = {_normalizar(nombre): nombre for nombre, _ in valores}
            exacto = normalizados.get(objetivo)
            coincidencias = [
                {"valor": nombre, "veces": veces}
                for nombre, veces in valores
                if objetivo in _normalizar(nombre)
                or _normalizar(nombre) in objetivo
            ]
            if not coincidencias and not exacto:
                cercanos = difflib.get_close_matches(
                    objetivo, list(normalizados), n=5, cutoff=0.6
                )
                coincidencias = [
                    {"valor": normalizados[cercano], "veces": 0}
                    for cercano in cercanos
                ]

            elegido = exacto
            if elegido is None and len(coincidencias) == 1:
                elegido = coincidencias[0]["valor"]
            return _json({
                "tabla": tabla,
                "columna": columna,
                "solicitado": valor,
                "valor": elegido,
                "ambiguo": elegido is None and len(coincidencias) > 1,
                "coincidencias": coincidencias[:10],
            })

        @tool
        def verificar_cifras(texto: str, evidencia: str = "") -> str:
            """Verifica que las cifras del texto aparezcan en la evidencia.

            Si no se pasa evidencia, usa la última consulta ejecutada. También
            detecta correo, teléfono, CURP y RFC. Devuelve una versión
            redactada del texto; no modifica la base.
            """
            fuente = evidencia
            if not fuente:
                fuente = json.dumps(
                    {
                        "sql": self._ultimo_sql,
                        "resultado": self._ultimo_resultado,
                    },
                    ensure_ascii=False,
                    default=str,
                )
            no_verificadas = verificar_cifras_texto(texto, fuente)
            redactado, pii = redactar_pii(texto)
            return _json({
                "ok": not no_verificadas and not pii,
                "cifras_no_verificadas": no_verificadas,
                "pii_detectada": pii,
                "texto_redactado": redactado,
            })

        herramientas = [
            listar_tablas,
            describir_tabla,
            valores_columna,
            validar_sql,
            ejecutar_consulta,
            graficar_consulta,
            catalogo_metricas,
            consultar_metrica,
            resolver_periodo,
            resolver_valor,
            verificar_cifras,
        ]

        # Todas las tools, incluso catalogos, requieren una sesion real.
        from functools import wraps
        def proteger(func):
            @wraps(func)
            def ejecutar(*args, **kwargs):
                try:
                    principal()
                    return func(*args, **kwargs)
                except PermissionError:
                    return _json({'error': 'Acceso denegado: permiso insuficiente o sesion invalida.',
                                  'tipo_error': 'autorizacion_denegada'})
            return ejecutar
        for herramienta in herramientas:
            herramienta.func = proteger(herramienta.func)
        return herramientas
