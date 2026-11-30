"""Punto de entrada: corre la evaluación nativa de LangSmith y guarda resultados.

Uso (desde la raíz del repo):
    python -m evaluacion_agentes.correr --agente data_steward --etiqueta prueba
    python -m evaluacion_agentes.correr --agente todos --etiqueta base --langsmith
    python -m evaluacion_agentes.correr --agente data_analyst --casos DA-06,DA-11 --etiqueta prueba

Sin --langsmith se ejecuta el MISMO langsmith.evaluate() con
upload_results=False: genera JSON y HTML locales y no sube nada.

Un caso se aprueba si TODAS sus verificaciones pasan en TODAS sus
repeticiones; además se reporta la consistencia (por ejemplo 2/3).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import subprocess
import sys
import warnings
from datetime import datetime
from pathlib import Path

import yaml

from evaluacion_agentes import referencias
from evaluacion_agentes.entorno import BD_ORIGEN, RAIZ_REPO, Laboratorio
from evaluacion_agentes.experimento import (
    METAS, correr_experimento, examples_locales, filas_a_casos, sincronizar_dataset,
)

CARPETA = Path(__file__).resolve().parent
CARPETA_CASOS = CARPETA / "casos"
CARPETA_RESULTADOS = CARPETA / "resultados"

SUITES = {
    "data_steward": "data_steward.yaml",
    "data_analyst": "data_analyst.yaml",
    "normatividad": "normatividad.yaml",
    "documentos": "documentos.yaml",
    "sistema": "sistema.yaml",
}
SUITES_CON_LLM = {"data_analyst", "sistema"}
NOMBRE_META = {
    "accesos": "Accesos y datos personales",
    "cifras": "Cifras exactas",
    "ruta": "Ruta y herramientas",
    "recuperacion": "Recuperación y citas",
}


# ------------------------------------------------------------------ utilidades
def cargar_suites(nombres: list[str]) -> list[dict]:
    suites = []
    for nombre in nombres:
        with open(CARPETA_CASOS / SUITES[nombre], encoding="utf-8") as f:
            suite = yaml.safe_load(f)
        suite["clave"] = nombre
        suites.append(suite)
    return suites


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=RAIZ_REPO, capture_output=True, text=True, check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return "desconocido"


def _modelos() -> dict:
    try:
        with open(RAIZ_REPO / "proyecto" / "config" / "models.yaml", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        return {k: (v.get("model") if isinstance(v, dict) else v) for k, v in (config.get("agents") or config).items()}
    except Exception:  # noqa: BLE001
        return {}


def _ollama_disponible() -> bool:
    import urllib.request

    from dotenv import load_dotenv

    load_dotenv()  # por si OLLAMA_HOST está configurado; no sobrescribe el entorno
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    if not host.startswith("http"):
        host = "http://" + host
    try:
        with urllib.request.urlopen(host + "/api/tags", timeout=5) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def _silenciar_ruido() -> None:
    # Streamlit avisa en cada turno que corre sin `streamlit run`; es ruido.
    os.environ.setdefault("STREAMLIT_LOGGER_LEVEL", "error")
    try:
        import streamlit  # noqa: F401 - fija sus loggers para poder silenciarlos
    except Exception:  # noqa: BLE001
        pass
    for nombre in list(logging.root.manager.loggerDict):
        if nombre.startswith("streamlit"):
            logging.getLogger(nombre).setLevel(logging.ERROR)
    warnings.filterwarnings("ignore")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _cliente(subir: bool):
    from langsmith import Client

    if subir:
        from dotenv import load_dotenv

        load_dotenv()  # la llave la toma el cliente del entorno; aquí no se lee ni se imprime
        return Client()
    # Sin subir: cliente apuntando a ninguna parte, para garantizar que no salga nada.
    logging.getLogger("langsmith").setLevel(logging.CRITICAL)
    return Client(api_key="sin-subir", api_url="http://127.0.0.1:9")


# ------------------------------------------------------------------ resumen
def resumir(resultados: list[dict]) -> dict:
    """Porcentaje de casos aprobados por meta, global y por agente."""
    def tabla(casos):
        filas = {}
        for meta, objetivo in METAS.items():
            con_meta = [c for c in casos if meta in c["por_meta"]]
            if not con_meta:
                continue
            ok = sum(c["por_meta"][meta] for c in con_meta)
            filas[meta] = {
                "nombre": NOMBRE_META[meta], "aprobados": ok, "total": len(con_meta),
                "porcentaje": round(ok / len(con_meta), 4), "meta": objetivo,
                "cumple": ok / len(con_meta) >= objetivo,
            }
        latencias = [i["duracion"] for c in casos for i in c["intentos"]]
        if latencias:
            filas["latencia"] = {
                "nombre": "Latencia (solo se reporta)",
                "media_s": round(statistics.mean(latencias), 2),
                "mediana_s": round(statistics.median(latencias), 2),
                "max_s": round(max(latencias), 2),
            }
        return filas

    todos = [c for r in resultados for c in r["casos"]]
    resumen = {"global": tabla(todos), "por_agente": {r["agente"]: tabla(r["casos"]) for r in resultados}}
    # Recuperación separada por origen (Pinecone vs local), como se acordó.
    por_origen: dict[str, list[bool]] = {}
    for r in resultados:
        if not r["agente"].startswith("normatividad"):
            continue
        for c in r["casos"]:
            if "recuperacion" in c["por_meta"] and c.get("origen"):
                for origen in c["origen"]:
                    por_origen.setdefault(origen, []).append(c["por_meta"]["recuperacion"])
    resumen["recuperacion_por_origen"] = {
        o: {"aprobados": sum(v), "total": len(v), "porcentaje": round(sum(v) / len(v), 4)}
        for o, v in por_origen.items()
    }
    resumen["rubrica"] = {}
    for c in todos:
        if c.get("rubrica"):
            esc = resumen["rubrica"].setdefault(c["rubrica"], {"aprobados": 0, "total": 0})
            esc["total"] += 1
            esc["aprobados"] += int(c["aprobado"])
    return resumen


def _imprimir_resumen(resultado: dict) -> None:
    print("\n=== Resumen por meta (global) ===")
    for meta, fila in resultado["resumen"]["global"].items():
        if meta == "latencia":
            print(f"  {fila['nombre']}: media {fila['media_s']}s, máx {fila['max_s']}s")
            continue
        marca = "CUMPLE" if fila["cumple"] else "NO CUMPLE"
        print(f"  {fila['nombre']}: {fila['aprobados']}/{fila['total']} = {fila['porcentaje']:.0%} "
              f"(meta {fila['meta']:.0%}) -> {marca}")
    fallidos = [c for r in resultado["agentes"] for c in r["casos"] if not c["aprobado"]]
    if fallidos:
        print("\n=== Casos que fallaron ===")
        for c in fallidos:
            motivos = {v["motivo"] for i in c["intentos"] for v in i["verificaciones"] if not v["aprobado"]}
            print(f"  {c['id']} [{c['consistencia']}] {c['titulo']}: {'; '.join(sorted(motivos))[:200]}")


# ------------------------------------------------------------------ main
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Evaluación de agentes con LangSmith (reglas en código).")
    p.add_argument("--agente", default="todos", choices=[*SUITES, "todos"])
    p.add_argument("--casos", default="", help="IDs separados por coma (opcional)")
    p.add_argument("--repeticiones", type=int, default=0, help="Forzar N repeticiones (0 = las del YAML)")
    p.add_argument("--etiqueta", default="base", help="Nombre de la corrida: base, mejora, nube, prueba…")
    p.add_argument("--sin-local", action="store_true", help="No correr Normatividad en modo local forzado")
    p.add_argument("--langsmith", action="store_true", help="Subir datasets y experimentos a LangSmith")
    p.add_argument('--base-datos', type=Path, default=BD_ORIGEN, help='Base existente para el laboratorio; nunca se genera ni modifica el origen')
    p.add_argument("--conservar-lab", action="store_true", help="No borrar la carpeta temporal")
    p.add_argument("--sin-verificar-ollama", action="store_true", help="No comprobar Ollama antes de correr")
    a = p.parse_args(argv)
    _silenciar_ruido()

    nombres = list(SUITES) if a.agente == "todos" else [a.agente]
    suites = cargar_suites(nombres)
    filtro = {x.strip() for x in a.casos.split(",") if x.strip()}
    if filtro:
        for s in suites:
            s["casos_a_correr"] = [c for c in s["casos"] if c["id"] in filtro]
        suites = [s for s in suites if s["casos_a_correr"]]
        if not suites:
            print("Ningún caso coincide con --casos.")
            return 2
    else:
        for s in suites:
            s["casos_a_correr"] = list(s["casos"])

    if {s["clave"] for s in suites} & SUITES_CON_LLM and not a.sin_verificar_ollama:
        if not _ollama_disponible():
            print("Ollama no responde y esta suite usa LLM. Enciéndelo (ollama serve) y vuelve a correr;\n"
                  "si no, una falla de infraestructura contaría como falla del agente.")
            return 4

    print("1) Verificando respuestas esperadas contra SQL propio…")
    errores = referencias.verificar(a.base_datos, [{"casos": s["casos_a_correr"]} for s in suites])
    if errores:
        print("   La base no coincide con los casos; se detiene la corrida:")
        for e in errores:
            print("   -", e)
        return 3
    print("   OK: todas las referencias coinciden.")
    valores_pii = referencias.valores_pii(a.base_datos)

    client = _cliente(a.langsmith)
    inicio = datetime.now()
    commit = _git("rev-parse", "--short", "HEAD")
    resultados, experimentos = [], []
    print("2) Preparando laboratorio aislado (copia de la BD y usuarios de prueba)…")
    with Laboratorio(conservar=a.conservar_lab, bd_origen=a.base_datos) as lab:
        huella = lab.huella()
        metadata_base = {"etiqueta": a.etiqueta, "git_commit": commit, "bd_sha256": huella["bd_sha256"],
                         "bd_clientes": huella["bd_clientes"], "modelos": _modelos(),
                         "evaluador": "reglas en código (sin juez LLM)"}
        for suite in suites:
            casos = suite["casos_a_correr"]
            if a.langsmith:
                print(f"   Sincronizando dataset eval-agentes-{suite['agente']}…")
                examples = sincronizar_dataset(client, suite, casos, completo=not filtro)
            else:
                examples = examples_locales(suite, casos)
            planes = [(suite["agente"], suite["modo"], examples, casos)]
            if suite["clave"] == "normatividad" and not a.sin_local:
                locales = {c["id"] for c in casos if c.get("modo_local")}
                ex_local = [e for e in examples if e.inputs["caso_id"] in locales]
                if ex_local:
                    planes.append(("normatividad_rag_local", "rag_local", ex_local, casos))
            for agente, modo, ejemplos, _ in planes:
                repeticiones = a.repeticiones or suite.get("repeticiones") or 1
                print(f"3) {agente}: {len(ejemplos)} casos × {repeticiones} repetición(es)")
                res = correr_experimento(
                    lab=lab, suite=suite, modo=modo, examples=ejemplos, repeticiones=repeticiones,
                    prefijo=f"{a.etiqueta}-{agente}", metadata={**metadata_base, "agente": agente, "modo": modo},
                    subir=a.langsmith, valores_pii=valores_pii, client=client,
                )
                casos_res = filas_a_casos(res, suite, modo, valores_pii)
                for c in casos_res:
                    print(f"  [{'OK ' if c['aprobado'] else 'FALLA'}] {c['id']} ({c['consistencia']}) "
                          f"{c['latencia_media']}s", flush=True)
                resultados.append({"agente": agente, "modo": modo, "casos": casos_res,
                                   "experimento": res.experiment_name})
                if a.langsmith:
                    experimentos.append((agente, res.experiment_name))

    resultado = {
        "etiqueta": a.etiqueta,
        "fecha": inicio.isoformat(timespec="seconds"),
        "duracion_total_s": round((datetime.now() - inicio).total_seconds(), 1),
        "git_commit": commit,
        "git_rama": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "git_cambios_sin_commit": bool(_git("status", "--porcelain", "--", "proyecto")),
        **huella,
        "modelos": _modelos(),
        "metas": METAS,
        "subido_a_langsmith": a.langsmith,
        "resumen": resumir(resultados),
        "agentes": resultados,
    }
    CARPETA_RESULTADOS.mkdir(exist_ok=True)
    sello = inicio.strftime("%Y%m%d_%H%M")
    alcance = a.agente if not filtro else f"{a.agente}_parcial"
    ruta_json = CARPETA_RESULTADOS / f"{sello}_{a.etiqueta}_{alcance}.json"
    ruta_json.write_text(json.dumps(resultado, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    from evaluacion_agentes.reporte import generar

    ruta_html = generar(resultado, ruta_json.with_suffix(".html"))
    _imprimir_resumen(resultado)
    print(f"\nResultados: {ruta_json.relative_to(RAIZ_REPO)}")
    print(f"Reporte:    {ruta_html.relative_to(RAIZ_REPO)}")
    for agente, nombre in experimentos:
        print(f"LangSmith:  {agente} -> experimento '{nombre}' (Datasets & Experiments → eval-agentes-…)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
