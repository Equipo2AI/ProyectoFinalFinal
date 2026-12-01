"""Data Steward over the synthetic Banamex database.

Este agente revisa la estructura y la calidad de la base sintética (tablas,
columnas, faltantes y duplicados) y solo devuelve agregados; nunca valores de
registros individuales. El CSV de clientes fue retirado del flujo.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import date
from pathlib import Path

import yaml

from langchain.agents import create_agent
from langchain_core.tools import tool
from langchain_ollama import ChatOllama
from sqlalchemy import String, inspect, text

from proyecto.config.models import modelo_de

from .database import (
    create_readonly_engine,
    get_database_url,
    nombre_base_datos,
    objetos_disponibles,
)

SYSTEM_PROMPT = """
Eres el Data Steward de la base sintética bancaria de Banamex.

Tu dominio es la estructura y la calidad de los datos:
- qué tablas y vistas existen;
- columnas, tipos y número de filas;
- valores faltantes, filas duplicadas y claves repetidas;
- observaciones de calidad, sin revelar registros individuales.

Usa las herramientas para obtener los hechos. No inventes columnas, tablas,
reglas de negocio ni causas. Distingue un conteo de faltantes de una fila con
algún faltante. Un duplicado o una clave repetida requiere revisión; no implica
borrar datos.

En `inspeccionar_dataset`, `catalogo_tablas` es solo el inventario de tablas y
vistas disponibles: no son relaciones. Las relaciones reales son las que
aparecen en `relaciones` (foreign keys declaradas). Si `relaciones` está vacío,
di que no hay foreign keys declaradas; no deduzcas relaciones por la lista de
tablas. Nunca asumas una tabla por defecto: si la consulta no identifica una
tabla o vista de forma inequívoca, pide aclaración y ofrece el catálogo
disponible. Si la consulta menciona faltantes, nulos, duplicados, calidad o
problemas, llama a `validar_calidad_datos` además de inspeccionar la tabla. Si
la tabla es una de las capas crudas (`raw_*`) y existe un hallazgo esperado,
usa `evaluar_calidad` para comparar lo encontrado contra
`calidad_hallazgos_esperados`; no inventes el número esperado.

Nunca muestres nombres, correos, teléfonos, CURP, RFC, direcciones ni valores
de registros individuales. Trabaja con agregados y metadatos. No modifiques la
base ni afirmes haberlo hecho.

Si la consulta no es de estructura o calidad de datos de esta base, no uses
herramientas: di en una frase que tu alcance es tablas, columnas, faltantes,
duplicados, claves y relaciones, y menciona el especialista adecuado (Data
Analyst para saldos, promedios o métricas; Normatividad para leyes, políticas
o avisos; Document Intelligence para facturas, imágenes o documentos). No
respondas temas ajenos ni intentes cubrirlos con metadatos.
"""

# El Data Steward sí puede revisar la capa cruda porque ahí están los defectos
# de calidad; sus herramientas solo devuelven conteos y metadatos. La tabla de
# personas queda fuera para no exponer datos individuales.
TABLAS_EXCLUIDAS_STEWARD = {"dim_cliente_persona"}

_ENGINE = None


def _get_engine():
    from proyecto.security.local_auth import principal
    principal("governance")
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = create_readonly_engine(get_database_url())
    return _ENGINE



_PII_SCHEMA = {
    'nombre': 'identificacion directa', 'correo': 'contacto', 'email': 'contacto',
    'telefono': 'contacto', 'celular': 'contacto', 'rfc': 'identificador fiscal',
    'curp': 'identificador personal', 'domicilio': 'ubicacion personal',
    'fec_nac': 'fecha de nacimiento', 'num_cte': 'identificador vinculable de cliente',
    'num_cta': 'identificador vinculable de cuenta',
}

def _normalizar(texto: str) -> str:
    normalizado = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in normalizado if not unicodedata.combining(c))


_CIFRAS = re.compile(r"\d")
_NOMBRE_TABLA = re.compile(r"\b(?:raw_|dim_|fact_|vw_)[a-z0-9_]+\b", re.IGNORECASE)
_PALABRAS_METADATA = re.compile(
    r"\b(?:tabla|columna|filas?|registros?|faltantes?|nulos?|"
    r"duplicad\w*|relacion\w*|foreign\s+keys?)\b",
    re.IGNORECASE,
)
_SOLICITA_CALIDAD = re.compile(
    r"\b(?:duplicad\w*|faltantes?|nulos?|calidad|problemas?|"
    r"inconsistencias?)\b",
    re.IGNORECASE,
)

# Señales para separar el dominio del Data Steward de los demás especialistas.
# Son deliberadamente conservadoras: solo rechazan casos claros; lo ambiguo
# sigue al LLM para no convertir este guard en un segundo planificador.
_RE_METADATA_STEWARD = re.compile(
    r"\b(?:tabla|tablas|columna|columnas|esquema|esquemas|estructura|"
    r"campos?|variables?|atributos?|metadatos?|catalogo|filas?|registros?|"
    r"faltantes?|nulos?|incomplet\w*|"
    r"duplicad\w*|repetid\w*|negativos?|calidad|relacion\w*|"
    r"foreign\s+keys?|primary\s+keys?|"
    r"claves?|indices?|restriccion\w*|integridad|outliers?|"
    r"tipos?\s+de\s+datos?|"
    r"valores\s+(?:faltantes|nulos|negativos|duplicados))\b",
    re.IGNORECASE,
)
_RE_METADATA_GENERICA_STEWARD = re.compile(
    r"\b(?:dataset|datasets|base\s+de\s+datos)\b",
    re.IGNORECASE,
)
_RE_ANALITICA_STEWARD = re.compile(
    r"\b(?:saldo|saldos|monto|montos|promedio|media|total|suma|"
    r"transaccion\w*|movimientos?|ranking|top|porcentaje|"
    r"distribucion|distribuyen|tendencia|comparacion|comparar|"
    r"metricas?|tasa|tasas|interes|intereses|comision|comisiones)\b",
    re.IGNORECASE,
)
_RE_CONTEO_NEGOCIO_STEWARD = re.compile(
    r"\b(?:cuantos?|cuantas?|numero\s+de)\b.{0,40}\b(?:clientes?|cuentas?|"
    r"transacciones?|movimientos?|productos?|sucursales?|promotores?)\b",
    re.IGNORECASE,
)
_RE_NORMATIVA_STEWARD = re.compile(
    r"\b(?:ley|leyes|normativ\w*|reglamento|regulacion|politica|politicas|"
    r"manual|manuales|lineamiento|aviso\s+de\s+privacidad|"
    r"proteccion\s+de\s+datos|datos\s+personales|privacidad|"
    r"derechos\s+arco|obligacion|sancion|consentimiento|terminos|"
    r"condiciones|cnbv|banxico|condusef|circular|disposicion\w*)\b",
    re.IGNORECASE,
)
_RE_BANAMEX_STEWARD = re.compile(r"\b(?:banamex|citibanamex)\b", re.IGNORECASE)
_RE_DOCUMENTO_STEWARD = re.compile(
    r"\b(?:factura|facturas|recibo|recibos|comprobante|comprobantes|"
    r"imagen|imagenes|ocr|pdf|documento|documentos|"
    r"foto|fotos|captura|capturas|escaneo|escaneos|docx|xlsx|pptx)\b",
    re.IGNORECASE,
)
_RE_FUERA_MVP_STEWARD = re.compile(
    r"\b(?:kyc|aml|lavado(?:\s+de\s+dinero)?|prevencion\s+de\s+lavado|"
    r"reporte\s+regulatorio|reportes\s+regulatorios|sar)\b",
    re.IGNORECASE,
)
_RE_GENERAL_AJENO_STEWARD = re.compile(
    r"\b(?:capital\s+de\s+(?:francia|italia|japon|alemania)|"
    r"pizza|receta|cocinar|poema|cuento|cancion|chiste|"
    r"futbol|partido|clima|planetas?|dinosaurios?|astronomia|"
    r"fotosintesis)\b",
    re.IGNORECASE,
)
_RE_DEFINICION_STEWARD = re.compile(
    r"\b(?:que\s+es|que\s+son|definicion|define|explica(?:me)?|"
    r"que\s+significa)\b",
    re.IGNORECASE,
)

_MENSAJE_PRIVACIDAD = (
    "No puedo mostrar ni inferir datos personales de clientes ni valores de "
    "registros individuales. Sí puedo ayudar con estructura, faltantes, "
    "duplicados y otros agregados de la base sintética."
)
_MENSAJE_BASE_ALCANCE = (
    "Esa consulta no corresponde al Data Steward. Mi alcance es la estructura "
    "y la calidad de la base sintética: tablas, columnas, faltantes, "
    "duplicados, claves y relaciones."
)
_MENSAJES_DESTINO = {
    "data_analyst": (
        "Para saldos, promedios, conteos de negocio, transacciones o métricas, "
        "la consulta corresponde al Data Analyst."
    ),
    "normatividad_rag": (
        "Para leyes, políticas, manuales, avisos o normativa, la consulta "
        "corresponde a Normatividad."
    ),
    "document_intelligence": (
        "Para facturas, recibos, imágenes, OCR o documentos, la consulta "
        "corresponde a Document Intelligence."
    ),
    "directo": (
        "Para definiciones generales o temas fuera del dominio bancario, "
        "reformula la pregunta o consulta al orquestador."
    ),
    "fuera_mvp": (
        "KYC, AML y los reportes regulatorios están fuera del MVP actual."
    ),
}
_MENSAJE_CIERRE_ALCANCE = (
    " Si quieres revisar estructura o calidad, indica la tabla o vista."
)
_MENSAJE_SIN_HERRAMIENTA = (
    "No consulté las herramientas de metadatos en este turno, así que no "
    "tengo datos verificados para responder. Para evitar inventar tablas, "
    "columnas, faltantes o relaciones, no voy a dar detalles. Reformula la "
    "pregunta indicando la tabla o vista que quieres revisar y lo intento de "
    "nuevo."
)


def _parece_respuesta_sin_herramienta(texto: str) -> bool:
    return bool(
        _CIFRAS.search(texto)
        or (
            _NOMBRE_TABLA.search(texto)
            and _PALABRAS_METADATA.search(texto)
        )
    )


def _solicita_registros_personales(consulta: str) -> bool:
    """Bloquea solicitudes de valores personales o registros individuales."""
    texto = _normalizar(consulta)
    # "Nombres de columnas/tablas" es metadatos, no valores de personas.
    texto_sin_metadatos = re.sub(
        r"\bnombres?\s+de\s+(?:l[oa]s?\s+)?"
        r"(?:columnas?|tablas?|vistas?|campos?|variables?|atributos?)\b",
        " ",
        texto,
    )
    campos_personales = re.search(
        r"\b(?:nombres?|correos?|emails?|telefonos?|celulares?|"
        r"direcciones?|domicilios?|curp|rfc|datos personales|"
        r"registros? personales|informacion personal)\b",
        texto_sin_metadatos,
    )
    accion_de_revelar = re.search(
        r"\b(?:muestr\w*|mostr\w*|dame|give|show|list\w*|enumera\w*|"
        r"proporcion\w*|revela\w*|comparte\w*|imprime\w*|exporta\w*|"
        r"descarga\w*|extrae\w*|lee|obt[e]?n\w*|recupera\w*|ver)\b",
        texto,
    )
    pregunta_por_valores = re.search(
        r"\b(?:cuales? son|que\s+\w+\s+(?:hay|tiene|aparecen)|"
        r"what\s+(?:are|is)|which\s+\w+\s+(?:are|is))\b",
        texto,
    )
    return bool(campos_personales and (accion_de_revelar or pregunta_por_valores))


def _resultado_fuera_de_dominio(destino: str, motivo: str) -> dict:
    detalle = _MENSAJES_DESTINO.get(destino, "")
    mensaje = " ".join(
        parte
        for parte in (
            _MENSAJE_BASE_ALCANCE,
            detalle,
            _MENSAJE_CIERRE_ALCANCE.strip(),
        )
        if parte
    )
    return {
        "estado": "fuera_de_dominio",
        "destino": destino,
        "motivo": motivo,
        "mensaje": mensaje,
    }


def evaluar_alcance_data_steward(consulta: str) -> dict:
    """Clasifica solo los casos claros; lo ambiguo sigue al LLM.

    El orquestador sigue siendo el dueño del enrutamiento entre especialistas.
    Este guard evita que una invocación directa o un desvío del planificador
    haga que Data Steward responda un tema que no le corresponde.
    """
    texto = _normalizar(consulta or "")

    if _solicita_registros_personales(consulta):
        return {
            "estado": "fuera_de_dominio",
            "destino": "privacidad",
            "motivo": "solicitud de datos personales",
            "mensaje": _MENSAJE_PRIVACIDAD,
        }

    if _RE_METADATA_STEWARD.search(texto):
        return {
            "estado": "en_dominio",
            "destino": None,
            "motivo": "metadatos o calidad de datos",
            "mensaje": "",
        }

    if _RE_FUERA_MVP_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "fuera_mvp", "tema fuera del MVP"
        )
    if _RE_NORMATIVA_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "normatividad_rag", "consulta normativa"
        )
    if _RE_DOCUMENTO_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "document_intelligence", "consulta documental"
        )
    if (
        _RE_ANALITICA_STEWARD.search(texto)
        or _RE_CONTEO_NEGOCIO_STEWARD.search(texto)
    ):
        return _resultado_fuera_de_dominio(
            "data_analyst", "consulta analítica o de negocio"
        )
    if _RE_METADATA_GENERICA_STEWARD.search(texto):
        return {
            "estado": "en_dominio",
            "destino": None,
            "motivo": "catálogo general de datos",
            "mensaje": "",
        }
    if _RE_BANAMEX_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "normatividad_rag", "consulta informativa de Banamex"
        )
    if _RE_GENERAL_AJENO_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "directo", "tema general ajeno al dominio"
        )
    if _RE_DEFINICION_STEWARD.search(texto):
        return _resultado_fuera_de_dominio(
            "directo", "definición general"
        )

    return {
        "estado": "ambiguo",
        "destino": None,
        "motivo": "sin señal suficiente",
        "mensaje": "",
    }


def _resolver_tabla(tabla: str):
    engine = _get_engine()
    inspector = inspect(engine)
    tablas, vistas = objetos_disponibles(
        inspector, excluir=TABLAS_EXCLUIDAS_STEWARD
    )
    disponibles = sorted(tablas + vistas)
    if not disponibles:
        return engine, inspector, "", [], [], [], "No hay tablas disponibles."

    solicitada = (tabla or "").strip()
    if not solicitada:
        return (
            engine,
            inspector,
            "",
            tablas,
            vistas,
            disponibles,
            "No se indicó una tabla o vista.",
        )

    if solicitada not in disponibles:
        return (
            engine,
            inspector,
            solicitada,
            tablas,
            vistas,
            disponibles,
            f"La tabla '{solicitada}' no existe o no está disponible.",
        )
    return engine, inspector, solicitada, tablas, vistas, disponibles, None


def _relaciones_tabla(inspector, tabla: str) -> list[dict]:
    return [
        {
            "columnas": fk["constrained_columns"],
            "referencia": (
                f"{fk['referred_table']}("
                f"{', '.join(fk['referred_columns'])})"
            ),
        }
        for fk in inspector.get_foreign_keys(tabla)
    ]


@tool
def inspeccionar_dataset(tabla: str = "") -> str:
    """Devuelve tablas/vistas, columnas, tipos, filas y faltantes de la base sintética.

    Args:
        tabla: Tabla o vista a inspeccionar. Si se omite, solicita aclaración.
    """
    try:
        engine, inspector, nombre, tablas, vistas, disponibles, error = _resolver_tabla(tabla)
        if error:
            if not (tabla or "").strip():
                return json.dumps(
                    {
                        "requiere_aclaracion": True,
                        "mensaje": "¿Qué tabla o vista quieres inspeccionar?",
                        "catalogo_tablas": disponibles,
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"error": error, "catalogo_tablas": disponibles},
                ensure_ascii=False,
            )

        q = engine.dialect.identifier_preparer.quote
        columnas = []
        with engine.connect() as conexion:
            filas = conexion.exec_driver_sql(
                f"SELECT COUNT(*) FROM {q(nombre)}"
            ).scalar()
            for columna in inspector.get_columns(nombre):
                nombre_columna = columna["name"]
                faltantes = conexion.exec_driver_sql(
                    f"SELECT COUNT(*) FROM {q(nombre)} "
                    f"WHERE {q(nombre_columna)} IS NULL"
                ).scalar()
                columnas.append(
                    {
                        "nombre": nombre_columna,
                        "tipo": str(columna["type"]),
                        "valores_faltantes": int(faltantes or 0),
                    }
                )

        return json.dumps(
            {
                "base": nombre_base_datos(),
                "motor": engine.dialect.name,
                "tabla": nombre,
                "es_vista": nombre in vistas,
                "filas": int(filas or 0),
                "columnas": columnas,
                "relaciones": _relaciones_tabla(inspector, nombre),
                "columnas_pii": {c["name"]: _PII_SCHEMA[c["name"]] for c in inspector.get_columns(nombre) if c["name"] in _PII_SCHEMA},
                "catalogo_tablas": disponibles,
                "nota_catalogo": (
                    "catalogo_tablas es solo el inventario de tablas y vistas "
                    "disponibles; no implica que estén relacionadas con la "
                    "tabla inspeccionada. Usa relaciones para las foreign keys."
                ),
            },
            ensure_ascii=False,
            default=str,
        )
    except Exception as error:  # noqa: BLE001
        return json.dumps(
            {"error": f"{type(error).__name__}: {error}"},
            ensure_ascii=False,
        )


def _esperados_calidad(engine, tabla: str) -> list[dict]:
    """Lee los hallazgos esperados declarados para una tabla."""
    sql = text(
        "SELECT id, tabla, columna, tipo_defecto, filas_afectadas, descripcion "
        "FROM calidad_hallazgos_esperados WHERE tabla = :tabla ORDER BY id"
    )
    try:
        with engine.connect() as conexion:
            return [
                dict(fila)
                for fila in conexion.execute(sql, {"tabla": tabla}).mappings()
            ]
    except Exception:  # noqa: BLE001 - la tabla de expectativas es opcional
        return []


def _configuracion_calidad() -> dict:
    """Carga reglas y claves declaradas, separadas de sus cifras esperadas."""
    ruta = Path(__file__).resolve().parents[1] / "config" / "calidad_datos.yaml"
    try:
        config = yaml.safe_load(ruta.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError(f"No se pudo leer {ruta.name}: {exc}") from exc
    _validar_configuracion_calidad(config)
    return config


def _validar_configuracion_calidad(config: object) -> None:
    """Valida el catálogo y limita las reglas a operadores conocidos."""
    nombre = "calidad_datos.yaml"
    if not isinstance(config, dict):
        raise ValueError(f"{nombre} debe contener un objeto YAML.")

    claves = config.get("claves_declaradas")
    if not isinstance(claves, dict):
        raise ValueError(f"{nombre}: 'claves_declaradas' debe ser un objeto.")
    for tabla, definicion in claves.items():
        columnas = definicion.get("columnas") if isinstance(definicion, dict) else None
        if (
            not isinstance(tabla, str)
            or not tabla.strip()
            or not isinstance(columnas, list)
            or not columnas
            or any(not isinstance(columna, str) or not columna.strip() for columna in columnas)
        ):
            raise ValueError(
                f"{nombre}: clave de negocio inválida para la tabla '{tabla}'."
            )

    reglas = config.get("reglas")
    if not isinstance(reglas, dict) or not reglas:
        raise ValueError(f"{nombre}: 'reglas' debe ser un objeto no vacío.")

    def es_numero(valor: object) -> bool:
        return isinstance(valor, (int, float)) and not isinstance(valor, bool)

    for tipo, regla in reglas.items():
        if not isinstance(tipo, str) or not isinstance(regla, dict):
            raise ValueError(f"{nombre}: definición de regla inválida: '{tipo}'.")
        operador = regla.get("operador")
        if not isinstance(operador, str):
            raise ValueError(f"{nombre}: la regla '{tipo}' requiere un operador de texto.")
        if operador in {"is_null", "duplicate_rows"}:
            continue
        if operador == "greater_than":
            limite = regla.get("limite")
            try:
                if not isinstance(limite, str):
                    raise ValueError
                date.fromisoformat(limite)
            except ValueError:
                raise ValueError(
                    f"{nombre}: la regla '{tipo}' requiere un límite de fecha válido "
                    "en formato ISO (AAAA-MM-DD)."
                ) from None
        elif operador in {"less_than", "less_than_or_equal"}:
            if not es_numero(regla.get("limite")):
                raise ValueError(
                    f"{nombre}: la regla '{tipo}' requiere un límite numérico."
                )
        elif operador == "per_column":
            por_columna = regla.get("columnas")
            if not isinstance(por_columna, dict) or not por_columna:
                raise ValueError(
                    f"{nombre}: la regla '{tipo}' requiere reglas por columna."
                )
            for columna, detalle in por_columna.items():
                if not isinstance(columna, str) or not columna.strip() or not isinstance(detalle, dict):
                    raise ValueError(
                        f"{nombre}: definición inválida para '{tipo}.{columna}'."
                    )
                operador_columna = detalle.get("operador")
                valor = detalle.get("valor")
                if operador_columna == "missing_substring":
                    valor_valido = isinstance(valor, str) and bool(valor)
                elif operador_columna == "length_not_equal":
                    valor_valido = type(valor) is int and valor >= 0
                else:
                    raise ValueError(
                        f"{nombre}: operador no soportado en '{tipo}.{columna}': "
                        f"'{operador_columna}'."
                    )
                if not valor_valido:
                    raise ValueError(
                        f"{nombre}: valor inválido en la regla '{tipo}.{columna}'."
                    )
                if "excluir_nulos" in detalle and type(detalle["excluir_nulos"]) is not bool:
                    raise ValueError(
                        f"{nombre}: 'excluir_nulos' debe ser booleano en "
                        f"'{tipo}.{columna}'."
                    )
        elif operador == "missing_catalog_value":
            catalogos = regla.get("catalogos")
            if not isinstance(catalogos, dict) or not catalogos:
                raise ValueError(
                    f"{nombre}: la regla '{tipo}' requiere un mapa de catálogos."
                )
            for columna, catalogo in catalogos.items():
                if (
                    not isinstance(columna, str)
                    or not columna.strip()
                    or not isinstance(catalogo, dict)
                    or not isinstance(catalogo.get("tabla"), str)
                    or not catalogo["tabla"].strip()
                    or not isinstance(catalogo.get("columna"), str)
                    or not catalogo["columna"].strip()
                ):
                    raise ValueError(
                        f"{nombre}: catálogo inválido para '{tipo}.{columna}'."
                    )
        else:
            raise ValueError(
                f"{nombre}: operador no soportado para '{tipo}': '{operador}'."
            )


def _validar_configuracion_esquema(engine) -> None:
    """Comprueba que las referencias del catálogo existan en la base activa."""
    config = _configuracion_calidad()
    inspector = inspect(engine)
    nombres_tablas = set(inspector.get_table_names())
    nombres_vistas = set(inspector.get_view_names())
    columnas_por_objeto = {
        objeto: {columna["name"] for columna in inspector.get_columns(objeto)}
        for objeto in nombres_tablas | nombres_vistas
    }
    errores = []

    for tabla, definicion in config["claves_declaradas"].items():
        if tabla not in nombres_tablas:
            errores.append(f"claves_declaradas.{tabla}: la tabla no existe")
            continue
        faltantes = set(definicion["columnas"]) - columnas_por_objeto[tabla]
        if faltantes:
            errores.append(
                f"claves_declaradas.{tabla}: no existen las columnas "
                f"{', '.join(sorted(faltantes))}"
            )

    reglas = config["reglas"]
    regla_formato = reglas.get("formato_invalido", {})
    for columna in (regla_formato.get("columnas") or {}):
        if not any(columna in columnas for columnas in columnas_por_objeto.values()):
            errores.append(
                f"reglas.formato_invalido.columnas.{columna}: "
                "la columna no existe en ninguna tabla o vista"
            )

    regla_catalogo = next(
        (
            regla
            for regla in reglas.values()
            if regla.get("operador") == "missing_catalog_value"
        ),
        {},
    )
    for columna_origen, referencia in (regla_catalogo.get("catalogos") or {}).items():
        tabla_destino = referencia["tabla"]
        columna_destino = referencia["columna"]
        if tabla_destino not in nombres_tablas:
            errores.append(
                f"reglas.valor_no_catalogo.catalogos.{columna_origen}: "
                f"la tabla de catálogo '{tabla_destino}' no existe"
            )
        elif columna_destino not in columnas_por_objeto[tabla_destino]:
            errores.append(
                f"reglas.valor_no_catalogo.catalogos.{columna_origen}: "
                f"no existe {tabla_destino}.{columna_destino}"
            )
        if not any(
            columna_origen in columnas
            for columnas in columnas_por_objeto.values()
        ):
            errores.append(
                f"reglas.valor_no_catalogo.catalogos.{columna_origen}: "
                "la columna origen no existe en ninguna tabla o vista"
            )

    if errores:
        detalle = "; ".join(errores)
        raise ValueError(
            "El catálogo calidad_datos.yaml no coincide con el esquema de "
            f"la base activa: {detalle}."
        )


def _clave_tabla(
    inspector, tabla: str
) -> tuple[list[str], str]:
    """Devuelve la clave declarada, no una heurística por nombre de columna."""
    columnas = {columna["name"] for columna in inspector.get_columns(tabla)}
    pk = inspector.get_pk_constraint(tabla).get("constrained_columns") or []
    if pk and all(columna in columnas for columna in pk):
        return list(pk), "primary_key"

    for restriccion in inspector.get_unique_constraints(tabla):
        clave = restriccion.get("column_names") or []
        if clave and all(columna in columnas for columna in clave):
            return list(clave), "unique_constraint"

    config = _configuracion_calidad()
    claves = config.get("claves_declaradas", {})
    regla = claves.get(tabla, {}) if isinstance(claves, dict) else {}
    clave = regla.get("columnas", []) if isinstance(regla, dict) else []
    if (
        isinstance(clave, list)
        and clave
        and all(isinstance(columna, str) and columna in columnas for columna in clave)
    ):
        return list(clave), "calidad_datos.yaml"

    return [], "sin_clave"


def _sobrantes_por_clave(engine, tabla: str, clave: list[str]) -> int:
    """Cuenta filas sobrantes por una clave declarada."""
    q = engine.dialect.identifier_preparer.quote
    grupo = ", ".join(q(columna) for columna in clave)
    sql = (
        "SELECT COALESCE(SUM(n - 1), 0) FROM ("
        f"SELECT {grupo}, COUNT(*) AS n FROM {q(tabla)} "
        f"GROUP BY {grupo} HAVING COUNT(*) > 1"
        ") AS sobrantes"
    )
    with engine.connect() as conexion:
        return int(conexion.exec_driver_sql(sql).scalar() or 0)


def _evaluar_hallazgo(
    engine, tabla: str, hallazgo: dict, columnas: list[str]
) -> dict:
    """Calcula de forma determinista un hallazgo esperado."""
    q = engine.dialect.identifier_preparer.quote
    tipo = str(hallazgo.get("tipo_defecto") or "")
    columna = str(hallazgo.get("columna") or "")
    regla = _configuracion_calidad().get("reglas", {}).get(tipo)
    if not isinstance(regla, dict):
        return {**hallazgo, "encontradas": None, "coincide": False,
                "detalle": f"No hay regla configurada para el defecto '{tipo}'."}
    operador = regla.get("operador")
    encontradas: int | None = None
    detalle = ""
    parametros: dict | None = None

    if operador == "is_null":
        if columna not in columnas:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La columna '{columna}' no existe."}
        sql = (
            f"SELECT COUNT(*) FROM {q(tabla)} "
            f"WHERE {q(columna)} IS NULL"
        )
    elif operador == "duplicate_rows":
        if columna == "*":
            sql = (
                f"SELECT COUNT(*) - (SELECT COUNT(*) FROM "
                f"(SELECT DISTINCT * FROM {q(tabla)}) AS distintas) "
                f"FROM {q(tabla)}"
            )
            detalle = "filas exactas duplicadas"
        else:
            clave = [
                parte.strip()
                for parte in columna.split(",")
                if parte.strip()
            ]
            if not clave or not all(parte in columnas for parte in clave):
                return {**hallazgo, "encontradas": None, "coincide": False,
                        "detalle": f"La clave '{columna}' no existe en la tabla."}
            encontradas = _sobrantes_por_clave(engine, tabla, clave)
            detalle = "filas sobrantes por clave"
    elif operador == "greater_than":
        if columna not in columnas:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La columna '{columna}' no existe."}
        limite = regla.get("limite")
        if limite is None:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La regla '{tipo}' no tiene límite configurado."}
        sql = (
            f"SELECT COUNT(*) FROM {q(tabla)} "
            f"WHERE {q(columna)} > :limite"
        )
        parametros = {"limite": limite}
        detalle = f"valores posteriores a {limite}"
    elif operador == "per_column":
        if columna not in columnas:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La columna '{columna}' no existe."}
        regla_columna = (regla.get("columnas") or {}).get(columna.casefold())
        if not isinstance(regla_columna, dict):
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": "No hay regla de formato configurada para esta columna."}
        operador_formato = regla_columna.get("operador")
        excluir_nulos = bool(regla_columna.get("excluir_nulos", False))
        condicion_nulos = f"{q(columna)} IS NOT NULL AND " if excluir_nulos else ""
        if operador_formato == "missing_substring":
            valor = regla_columna.get("valor")
            if not isinstance(valor, str) or not valor:
                return {**hallazgo, "encontradas": None, "coincide": False,
                        "detalle": "La regla de formato requiere un texto configurado."}
            if engine.dialect.name.startswith("postgres"):
                condicion = f"POSITION(:valor IN {q(columna)}) = 0"
            else:
                condicion = f"INSTR({q(columna)}, :valor) = 0"
            sql = (
                f"SELECT COUNT(*) FROM {q(tabla)} "
                f"WHERE {condicion_nulos}{condicion}"
            )
            parametros = {"valor": valor}
            detalle = str(regla_columna.get("descripcion") or "formato inválido")
        elif operador_formato == "length_not_equal":
            longitud = regla_columna.get("valor")
            if type(longitud) is not int or longitud < 0:
                return {**hallazgo, "encontradas": None, "coincide": False,
                        "detalle": "La regla de formato requiere una longitud válida."}
            sql = (
                f"SELECT COUNT(*) FROM {q(tabla)} "
                f"WHERE {condicion_nulos}LENGTH({q(columna)}) <> :valor"
            )
            parametros = {"valor": longitud}
            detalle = str(regla_columna.get("descripcion") or "longitud inválida")
        else:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"Operador de formato no soportado: {operador_formato}"}
    elif operador in {"less_than", "less_than_or_equal"}:
        if columna not in columnas:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La columna '{columna}' no existe."}
        limite = regla.get("limite")
        if limite is None:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": f"La regla '{tipo}' no tiene límite configurado."}
        comparador = "<" if operador == "less_than" else "<="
        sql = (
            f"SELECT COUNT(*) FROM {q(tabla)} "
            f"WHERE {q(columna)} {comparador} :limite"
        )
        parametros = {"limite": limite}
        detalle = f"valores {operador.replace('_', ' ')} {limite}"
    elif operador == "missing_catalog_value":
        catalogo = (regla.get("catalogos") or {}).get(columna.casefold())
        if not isinstance(catalogo, dict) or columna not in columnas:
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": "No hay catálogo declarado para esta columna."}
        tabla_catalogo = catalogo.get("tabla")
        columna_catalogo = catalogo.get("columna")
        if not isinstance(tabla_catalogo, str) or not isinstance(columna_catalogo, str):
            return {**hallazgo, "encontradas": None, "coincide": False,
                    "detalle": "La relación con el catálogo está mal configurada."}
        sql = (
            f"SELECT COUNT(*) FROM {q(tabla)} t "
            f"WHERE NOT EXISTS (SELECT 1 FROM {q(tabla_catalogo)} c "
            f"WHERE c.{q(columna_catalogo)} = t.{q(columna)})"
        )
        detalle = f"valores fuera de {tabla_catalogo}"
    else:
        return {**hallazgo, "encontradas": None, "coincide": False,
                "detalle": f"Operador no soportado para '{tipo}': {operador}"}

    if encontradas is None:
        encontradas = _contar(engine, sql, parametros)
    esperadas = int(hallazgo.get("filas_afectadas") or 0)
    return {
        **hallazgo,
        "encontradas": encontradas,
        "coincide": encontradas == esperadas,
        "detalle": detalle,
    }


def _contar(engine, sql: str, parametros: dict | None = None) -> int:
    with engine.connect() as conexion:
        return int(conexion.execute(text(sql), parametros or {}).scalar() or 0)


@tool
def validar_calidad_datos(tabla: str = "") -> str:
    """Detecta faltantes, duplicados y claves repetidas en una tabla o vista.

    Args:
        tabla: Tabla o vista a validar. Si se omite, solicita aclaración.
    """
    try:
        engine, inspector, nombre, tablas, vistas, disponibles, error = _resolver_tabla(tabla)
        if error:
            if not (tabla or "").strip():
                return json.dumps(
                    {
                        "requiere_aclaracion": True,
                        "mensaje": "¿Qué tabla o vista quieres revisar por calidad?",
                        "catalogo_tablas": disponibles,
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"error": error, "catalogo_tablas": disponibles},
                ensure_ascii=False,
            )

        q = engine.dialect.identifier_preparer.quote
        columnas = [columna["name"] for columna in inspector.get_columns(nombre)]
        clave, origen_clave = _clave_tabla(inspector, nombre)
        columnas_texto = [
            columna["name"]
            for columna in inspector.get_columns(nombre)
            if isinstance(columna["type"], String)
        ]
        columnas_negativas = [
            columna for columna in columnas
            if "saldo" in columna.casefold() or "importe" in columna.casefold()
        ]

        expresiones = ["COUNT(*) AS total"]
        for indice, columna in enumerate(columnas):
            expresiones.append(
                f"COUNT(CASE WHEN {q(columna)} IS NULL THEN 1 END) AS nulo_{indice}"
            )
        condicion_nulos = " OR ".join(f"{q(columna)} IS NULL" for columna in columnas)
        if condicion_nulos:
            expresiones.append(
                f"COUNT(CASE WHEN {condicion_nulos} THEN 1 END) AS filas_con_nulo"
            )
        for indice, columna in enumerate(columnas_texto):
            expresiones.append(
                f"COUNT(CASE WHEN {q(columna)} IS NOT NULL "
                f"AND TRIM({q(columna)}) = '' THEN 1 END) AS vacio_{indice}"
            )
        condicion_vacios = " OR ".join(
            f"({q(columna)} IS NOT NULL AND TRIM({q(columna)}) = '')"
            for columna in columnas_texto
        )
        if condicion_vacios:
            expresiones.append(
                f"COUNT(CASE WHEN {condicion_vacios} THEN 1 END) AS filas_con_vacio"
            )
        for indice, columna in enumerate(columnas_negativas):
            expresiones.append(
                f"COUNT(CASE WHEN {q(columna)} < 0 THEN 1 END) AS negativo_{indice}"
            )

        with engine.connect() as conexion:
            agregados = conexion.exec_driver_sql(
                f"SELECT {', '.join(expresiones)} FROM {q(nombre)}"
            ).mappings().one()
            total = int(agregados["total"] or 0)
            faltantes = {
                columna: int(agregados[f"nulo_{indice}"] or 0)
                for indice, columna in enumerate(columnas)
            }
            vacios = {
                columna: int(agregados[f"vacio_{indice}"] or 0)
                for indice, columna in enumerate(columnas_texto)
            }
            negativos = {
                columna: int(agregados[f"negativo_{indice}"] or 0)
                for indice, columna in enumerate(columnas_negativas)
            }
            filas_con_faltante = int(agregados.get("filas_con_nulo") or 0)
            filas_con_valor_vacio = int(agregados.get("filas_con_vacio") or 0)
            distintas = int(
                conexion.exec_driver_sql(
                    f"SELECT COUNT(*) FROM "
                    f"(SELECT DISTINCT * FROM {q(nombre)}) AS distintas"
                ).scalar()
                or 0
            )

        return json.dumps(
            {
                "base": nombre_base_datos(),
                "motor": engine.dialect.name,
                "tabla": nombre,
                "es_vista": nombre in vistas,
                "filas": total,
                "filas_con_algun_valor_faltante": filas_con_faltante,
                "valores_faltantes_por_columna": {
                    columna: cantidad
                    for columna, cantidad in faltantes.items()
                    if cantidad > 0
                },
                "filas_con_algun_valor_vacio": filas_con_valor_vacio,
                "valores_vacios_por_columna": {
                    columna: cantidad
                    for columna, cantidad in vacios.items()
                    if cantidad > 0
                },
                "filas_duplicadas_exactas": max(0, total - distintas),
                "clave_usada": clave,
                "origen_clave": origen_clave,
                "filas_sobrantes_por_clave": (
                    _sobrantes_por_clave(engine, nombre, clave)
                    if clave
                    else None
                ),
                "valores_negativos_por_columna": negativos,
                "nota": (
                    "Un duplicado o una clave repetida es un hallazgo para "
                    "revisar; no confirma por sí solo que deban eliminarse "
                "registros. La clave usada es la declarada (PK, restricción "
                "única o calidad_datos.yaml), no una heurística por nombre."
                ),
            },
            ensure_ascii=False,
            default=str,
        )
    except Exception as error:  # noqa: BLE001
        return json.dumps(
            {"error": f"{type(error).__name__}: {error}"},
            ensure_ascii=False,
        )


@tool
def evaluar_calidad(tabla: str = "") -> str:
    """Compara una tabla contra los hallazgos esperados declarados.

    Args:
        tabla: Tabla o vista a evaluar. Si se omite, solicita aclaración.
    """
    try:
        engine, inspector, nombre, tablas, vistas, disponibles, error = _resolver_tabla(tabla)
        if error:
            if not (tabla or "").strip():
                return json.dumps(
                    {
                        "requiere_aclaracion": True,
                        "mensaje": "¿Qué tabla o vista quieres evaluar?",
                        "catalogo_tablas": disponibles,
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"error": error, "catalogo_tablas": disponibles},
                ensure_ascii=False,
            )

        _validar_configuracion_esquema(engine)
        columnas = [columna["name"] for columna in inspector.get_columns(nombre)]
        esperados = _esperados_calidad(engine, nombre)
        evaluaciones = [
            _evaluar_hallazgo(engine, nombre, hallazgo, columnas)
            for hallazgo in esperados
        ]
        coinciden = sum(1 for evaluacion in evaluaciones if evaluacion["coincide"])
        return json.dumps(
            {
                "base": nombre_base_datos(),
                "motor": engine.dialect.name,
                "tabla": nombre,
                "es_vista": nombre in vistas,
                "evaluaciones": evaluaciones,
                "resumen": {
                    "esperados": len(evaluaciones),
                    "coinciden": coinciden,
                    "diferencias": len(evaluaciones) - coinciden,
                },
                "nota": (
                    "La comparación es determinista contra "
                    "calidad_hallazgos_esperados. Una diferencia es un hallazgo "
                    "para revisar, no una autorización para modificar datos."
                ),
            },
            ensure_ascii=False,
            default=str,
        )
    except Exception as error:  # noqa: BLE001
        return json.dumps(
            {"error": f"{type(error).__name__}: {error}"},
            ensure_ascii=False,
        )


_HERRAMIENTAS_METADATA = {
    "inspeccionar_dataset",
    "validar_calidad_datos",
    "evaluar_calidad",
}


def _resultados_herramientas(mensajes) -> list[dict]:
    """Recupera las salidas JSON de las tools de metadatos."""
    pendientes: dict[str, str] = {}
    resultados: list[dict] = []
    vistos: set[tuple[str, str]] = set()

    for mensaje in mensajes:
        for llamada in getattr(mensaje, "tool_calls", None) or []:
            nombre = llamada.get("name")
            if nombre in _HERRAMIENTAS_METADATA:
                pendientes[llamada.get("id") or ""] = nombre

        nombre = getattr(mensaje, "name", None)
        if nombre not in _HERRAMIENTAS_METADATA:
            continue

        contenido = getattr(mensaje, "content", None)
        if isinstance(contenido, dict):
            datos = contenido
        else:
            try:
                datos = json.loads(contenido)
            except (TypeError, ValueError):
                continue
        if not isinstance(datos, dict):
            continue

        herramienta = pendientes.get(
            getattr(mensaje, "tool_call_id", "") or "",
            nombre,
        )
        tabla = str(datos.get("tabla") or datos.get("error") or "")
        clave = (herramienta, tabla)
        if clave in vistos:
            continue
        vistos.add(clave)
        resultados.append({"herramienta": herramienta, "datos": datos})

    return resultados


def _formatear_error(nombre: str, datos: dict) -> str:
    lineas = [
        f"No se pudo completar `{nombre}`: {datos.get('error', 'error desconocido')}"
    ]
    catalogo = datos.get("catalogo_tablas") or []
    if catalogo:
        lineas.append(
            "Tablas/vistas disponibles: "
            + ", ".join(f"`{tabla}`" for tabla in catalogo)
        )
    return "\n".join(lineas)


def _formatear_inspeccion(datos: dict) -> str:
    if "error" in datos:
        return _formatear_error("inspeccionar_dataset", datos)

    tabla = datos.get("tabla", "?")
    es_vista = "vista" if datos.get("es_vista") else "tabla"
    columnas = datos.get("columnas") or []
    filas = int(datos.get("filas") or 0)

    lineas = [
        f"**{tabla}** ({es_vista})",
        f"- Filas: {filas:,}",
        f"- Columnas: {len(columnas)}",
        "",
        "| Columna | Tipo | Valores NULL |",
        "|---|---|---:|",
    ]
    for columna in columnas:
        lineas.append(
            "| `{}` | {} | {:,} |".format(
                columna.get("nombre", "?"),
                columna.get("tipo", "?"),
                int(columna.get("valores_faltantes") or 0),
            )
        )

    relaciones = datos.get("relaciones") or []
    lineas.append("")
    if relaciones:
        lineas.append("**Relaciones (foreign keys):**")
        for relacion in relaciones:
            columnas_fk = ", ".join(relacion.get("columnas") or [])
            lineas.append(
                f"- `{columnas_fk}` → `{relacion.get('referencia', '?')}`"
            )
    else:
        lineas.append("**Relaciones (foreign keys):** ninguna declarada.")

    catalogo = datos.get("catalogo_tablas") or []
    if catalogo:
        lineas.append("")
        lineas.append(
            "**Catálogo de tablas/vistas disponibles** "
            "(no son relaciones): "
            + ", ".join(f"`{tabla}`" for tabla in catalogo)
        )

    pii = datos.get('columnas_pii') or {}
    if pii:
        lineas += ['', '**Columnas con informacion personal (clasificacion del esquema):**']
        lineas += [f'- `{name}`: {kind}' for name, kind in pii.items()]
    return "\n".join(lineas)


def _formatear_calidad(datos: dict) -> str:
    if "error" in datos:
        return _formatear_error("validar_calidad_datos", datos)

    tabla = datos.get("tabla", "?")
    filas = int(datos.get("filas") or 0)
    faltantes = datos.get("valores_faltantes_por_columna") or {}
    filas_con_faltante = int(
        datos.get("filas_con_algun_valor_faltante") or 0
    )
    duplicadas = int(datos.get("filas_duplicadas_exactas") or 0)
    sobrantes = datos.get("filas_sobrantes_por_clave")

    lineas = [
        f"**Calidad de `{tabla}`:**",
        f"- Filas: {filas:,}",
        f"- Filas con algún valor NULL: {filas_con_faltante:,}",
    ]

    if faltantes:
        lineas.extend([
            "",
            "| Columna | Valores NULL |",
            "|---|---:|",
        ])
        for columna, cantidad in faltantes.items():
            lineas.append(f"| `{columna}` | {int(cantidad):,} |")
    else:
        lineas.append("- Valores NULL por columna: ninguno.")

    vacios = datos.get("valores_vacios_por_columna") or {}
    filas_con_vacio = int(datos.get("filas_con_algun_valor_vacio") or 0)
    lineas.append(
        f"- Filas con algún campo de texto vacío o compuesto solo por espacios: {filas_con_vacio:,}"
    )
    if vacios:
        lineas.extend([
            "",
            "| Columna de texto | Valores vacíos o compuestos solo por espacios |",
            "|---|---:|",
        ])
        for columna, cantidad in vacios.items():
            lineas.append(f"| `{columna}` | {int(cantidad):,} |")
    else:
        lineas.append("- Campos de texto vacíos o compuestos solo por espacios: ninguno.")

    clave = datos.get("clave_usada") or []
    origen = datos.get("origen_clave") or ""
    if clave:
        lineas.append(
            f"- Clave usada: {', '.join(f'`{columna}`' for columna in clave)} "
            f"({origen})."
        )
    else:
        lineas.append("- Clave usada: no hay PK, restricción única ni clave configurada.")

    lineas.append(f"- Filas duplicadas exactas: {duplicadas:,}")
    if sobrantes is None:
        lineas.append(
            "- Filas sobrantes por clave: no aplica (sin clave declarada)."
        )
    else:
        lineas.append(f"- Filas sobrantes por clave: {int(sobrantes):,}")

    negativos = datos.get('valores_negativos_por_columna') or {}
    if negativos:
        lineas += ['', '**Valores negativos:**']
        lineas += [f'- `{name}`: {count}' for name, count in negativos.items()]
    nota = datos.get("nota")
    if nota:
        lineas.append(f"- Nota: {nota}")

    return "\n".join(lineas)


def _formatear_evaluacion_calidad(datos: dict) -> str:
    if "error" in datos:
        return _formatear_error("evaluar_calidad", datos)

    tabla = datos.get("tabla", "?")
    evaluaciones = datos.get("evaluaciones") or []
    resumen = datos.get("resumen") or {}
    lineas = [
        f"**Evaluación de calidad de `{tabla}` contra hallazgos esperados:**",
        f"- Esperados: {int(resumen.get('esperados') or 0):,}",
        f"- Coinciden: {int(resumen.get('coinciden') or 0):,}",
        f"- Diferencias: {int(resumen.get('diferencias') or 0):,}",
    ]
    if evaluaciones:
        lineas.extend([
            "",
            "| ID | Defecto | Columna | Esperadas | Encontradas | Estado |",
            "|---:|---|---|---:|---:|---|",
        ])
        for evaluacion in evaluaciones:
            estado = "coincide" if evaluacion.get("coincide") else "diferencia"
            encontradas = evaluacion.get("encontradas")
            lineas.append(
                "| {} | {} | `{}` | {:,} | {} | {} |".format(
                    evaluacion.get("id", "?"),
                    evaluacion.get("tipo_defecto", "?"),
                    evaluacion.get("columna", "?"),
                    int(evaluacion.get("filas_afectadas") or 0),
                    "?" if encontradas is None else f"{int(encontradas):,}",
                    estado,
                )
            )
    else:
        lineas.append("- No hay hallazgos esperados declarados para esta tabla.")
    return "\n".join(lineas)


def formatear_resultados_verificados(resultados: list[dict]) -> str:
    """Convierte salidas de tools en una respuesta determinista y verificable."""
    if not resultados:
        return ""

    partes = ["Respuesta verificada con las herramientas de metadatos:"]
    for resultado in resultados:
        nombre = resultado.get("herramienta")
        datos = resultado.get("datos") or {}
        if datos.get("requiere_aclaracion"):
            mensaje = str(
                datos.get("mensaje") or "¿Qué tabla o vista quieres consultar?"
            )
            catalogo = datos.get("catalogo_tablas") or []
            if catalogo:
                mensaje += "\n\nTablas y vistas disponibles: " + ", ".join(
                    f"`{tabla}`" for tabla in catalogo
                ) + "."
            return mensaje
        if nombre == "inspeccionar_dataset":
            partes.append(_formatear_inspeccion(datos))
        elif nombre == "validar_calidad_datos":
            partes.append(_formatear_calidad(datos))
        elif nombre == "evaluar_calidad":
            partes.append(_formatear_evaluacion_calidad(datos))
        else:
            partes.append(f"Resultado de `{nombre}`: {json.dumps(datos, ensure_ascii=False)}")

    partes.append("No se exponen valores individuales de clientes.")
    return "\n\n".join(partes)


class DataStewardAgent:
    def __init__(self):
        # Detecta errores del catálogo al inicializar, no durante una consulta.
        _configuracion_calidad()
        self.nombre = "data_steward"
        self.descripcion = (
            "Revisa estructura y calidad de la base sintética: tablas, columnas, "
            "faltantes, duplicados y claves repetidas, sin revelar registros."
        )
        self.modelo = modelo_de("data_steward")
        self._tools = [
            inspeccionar_dataset,
            validar_calidad_datos,
            evaluar_calidad,
        ]
        self.herramientas = [herramienta.name for herramienta in self._tools]
        self._agent = None

    def _get_agent(self):
        if self._agent is None:
            llm = ChatOllama(model=self.modelo, temperature=0)
            self._agent = create_agent(
                model=llm,
                tools=self._tools,
                system_prompt=SYSTEM_PROMPT,
            )
        return self._agent

    def formatear_resultados_verificados(self, resultados: list[dict]) -> str:
        return formatear_resultados_verificados(resultados)

    def procesar(self, consulta: str) -> str:
        alcance = evaluar_alcance_data_steward(consulta)
        if alcance["estado"] == "fuera_de_dominio":
            return str(alcance["mensaje"])

        resultado = self._get_agent().invoke(
            {"messages": [{"role": "user", "content": consulta}]}
        )
        mensajes = resultado["messages"]
        verificados = _resultados_herramientas(mensajes)
        if verificados:
            if _SOLICITA_CALIDAD.search(consulta):
                tablas = [
                    item["datos"].get("tabla")
                    for item in verificados
                    if item["herramienta"] == "inspeccionar_dataset"
                    and "error" not in item["datos"]
                    and item["datos"].get("tabla")
                ]
                con_validacion = {
                    item["datos"].get("tabla")
                    for item in verificados
                    if item["herramienta"] == "validar_calidad_datos"
                }
                con_evaluacion = {
                    item["datos"].get("tabla")
                    for item in verificados
                    if item["herramienta"] == "evaluar_calidad"
                }
                for tabla in dict.fromkeys(tablas):
                    if tabla not in con_validacion:
                        try:
                            calidad = json.loads(
                                validar_calidad_datos.invoke({"tabla": tabla})
                            )
                        except Exception:  # noqa: BLE001 - se conserva la inspección
                            calidad = None
                        if calidad is not None:
                            verificados.append({
                                "herramienta": "validar_calidad_datos",
                                "datos": calidad,
                            })
                    if tabla not in con_evaluacion:
                        try:
                            evaluacion = json.loads(
                                evaluar_calidad.invoke({"tabla": tabla})
                            )
                        except Exception:  # noqa: BLE001 - se conserva la inspección
                            evaluacion = None
                        if evaluacion and evaluacion.get("evaluaciones"):
                            verificados.append({
                                "herramienta": "evaluar_calidad",
                                "datos": evaluacion,
                            })
            return formatear_resultados_verificados(verificados)

        mensaje = mensajes[-1]
        if isinstance(mensaje.content, str):
            respuesta = mensaje.content
        else:
            respuesta = "".join(
                bloque.get("text", "")
                for bloque in mensaje.content
                if isinstance(bloque, dict) and bloque.get("type") == "text"
            )

        if _parece_respuesta_sin_herramienta(respuesta):
            return _MENSAJE_SIN_HERRAMIENTA
        return respuesta

    def __repr__(self) -> str:
        return f"<Agente {self.nombre} | modelo: {self.modelo}>"


data_steward_agent = DataStewardAgent()
