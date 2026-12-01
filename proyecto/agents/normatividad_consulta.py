"""Comprensión determinista de consultas normativas (sin LLM ni red).

Lo usan solo el agente de normatividad y su búsqueda léxica local:

- Expande siglas del dominio (CONDUSEF, ARCO, AFORE...) a su nombre largo,
  porque las leyes suelen usar la forma larga ("la Comisión Nacional") y el
  usuario la sigla.
- Detecta cuando la consulta nombra un documento del corpus ("según el aviso
  de privacidad"), para darle preferencia sin excluir a los demás.
"""

from __future__ import annotations

import re
import unicodedata

# Sigla normalizada -> (forma larga, exige mayúsculas en la consulta).
# Las siglas que también son palabras comunes en español ("une", "sic",
# "cat") solo se expanden si el usuario las escribe en mayúsculas.
GLOSARIO: dict[str, tuple[str, bool]] = {
    "condusef": (
        "Comisión Nacional para la Protección y Defensa de los Usuarios de "
        "Servicios Financieros",
        False,
    ),
    "cnbv": ("Comisión Nacional Bancaria y de Valores", False),
    "consar": ("Comisión Nacional del Sistema de Ahorro para el Retiro", False),
    "afore": ("Administradora de Fondos para el Retiro", False),
    "afores": ("Administradora de Fondos para el Retiro", False),
    "arco": ("acceso rectificación cancelación oposición", False),
    "lfpdppp": (
        "Ley Federal de Protección de Datos Personales en Posesión de los "
        "Particulares",
        False,
    ),
    "banxico": ("Banco de México", False),
    "spei": ("Sistema de Pagos Electrónicos Interbancarios", False),
    "sic": ("Sociedad de Información Crediticia", True),
    "cat": ("Costo Anual Total", True),
    "une": ("Unidad Especializada de Atención a Usuarios", True),
    "udi": ("Unidades de Inversión", True),
    "udis": ("Unidades de Inversión", True),
}

# Frase con la que el usuario nombra un documento -> fragmento del nombre de
# archivo. Ambos lados se comparan "compactados" (sin acentos, espacios ni
# signos), así que no dependen de mayúsculas ni de NFC/NFD.
ALIAS_DOCUMENTOS: tuple[tuple[str, str], ...] = (
    ("aviso de privacidad", "aviso de privacidad"),
    ("aviso legal", "aviso legal"),
    ("terminos y condiciones", "terminos y condiciones"),
    ("circular unica", "circular unica"),
    ("ley federal de proteccion de datos", "ley federal de proteccion de datos"),
    ("ley de proteccion de datos", "ley federal de proteccion de datos"),
    ("lfpdppp", "ley federal de proteccion de datos"),
    ("sociedades de informacion crediticia", "sociedades de informacion crediticia"),
    ("proteccion y defensa", "proteccion y defensa"),
)

_LARGO_MINIMO_NOMBRE = 5


def normalizar(texto: str) -> str:
    """Minúsculas sin acentos; conserva espacios y signos."""
    descompuesto = unicodedata.normalize("NFKD", texto or "").casefold()
    return "".join(c for c in descompuesto if not unicodedata.combining(c))


def compactar(texto: str) -> str:
    """Solo letras y dígitos ASCII: 'Aviso de Privacidad' -> 'avisodeprivacidad'."""
    return re.sub(r"[^a-z0-9]", "", normalizar(texto))


def _tokens_originales(consulta: str) -> list[str]:
    return re.findall(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]+", consulta or "")


def siglas(consulta: str) -> dict[str, str]:
    """Siglas del glosario presentes en la consulta -> forma larga."""
    encontradas: dict[str, str] = {}
    for token in _tokens_originales(consulta):
        clave = normalizar(token)
        entrada = GLOSARIO.get(clave)
        if entrada is None:
            continue
        expansion, exige_mayusculas = entrada
        if exige_mayusculas and not token.isupper():
            continue
        encontradas[clave] = expansion
    return encontradas


def expandir(consulta: str) -> str:
    """Consulta + formas largas de sus siglas, para la búsqueda (no para filtrar)."""
    expansiones = [
        expansion
        for expansion in dict.fromkeys(siglas(consulta).values())
        if compactar(expansion) not in compactar(consulta)
    ]
    if not expansiones:
        return consulta
    return f"{consulta} ({'; '.join(expansiones)})"


def _nombre_base(fuente: str) -> str:
    nombre = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", fuente or "")
    return re.sub(r"\([^)]*\)", " ", nombre)


def fuentes_mencionadas(consulta: str, fuentes) -> list[str]:
    """Documentos del corpus que la consulta nombra explícitamente.

    Usa la tabla de alias y, además, cualquier nombre de archivo corto que
    aparezca completo en la consulta ("afore", "crédito hipotecario").
    """
    consulta_compacta = compactar(consulta)
    if not consulta_compacta:
        return []
    fragmentos = [
        compactar(destino)
        for frase, destino in ALIAS_DOCUMENTOS
        if compactar(frase) in consulta_compacta
    ]
    mencionadas: list[str] = []
    for fuente in dict.fromkeys(fuentes or []):
        nombre = compactar(fuente)
        base = compactar(_nombre_base(fuente))
        if any(fragmento in nombre for fragmento in fragmentos) or (
            len(base) >= _LARGO_MINIMO_NOMBRE and base in consulta_compacta
        ):
            mencionadas.append(fuente)
    return mencionadas


def variantes_unicode(fuente: str) -> list[str]:
    """NFC y NFD: macOS guarda nombres en NFD y Pinecone compara bytes exactos."""
    return list(
        dict.fromkeys(
            [
                fuente,
                unicodedata.normalize("NFC", fuente),
                unicodedata.normalize("NFD", fuente),
            ]
        )
    )
