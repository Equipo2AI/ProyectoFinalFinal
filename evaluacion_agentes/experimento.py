"""Evaluación nativa con LangSmith: dataset → target → evaluators → experimento.

Correspondencia con los conceptos de LangSmith:
    Dataset            eval-agentes-<agente>   (uno por agente)
    Example            un caso del YAML        inputs = caso; reference_outputs = verificaciones
    Target             ``crear_target``        llama al agente dentro del laboratorio
    Evaluators         uno por meta            accesos, cifras, ruta, recuperacion (+ aprobado)
    Summary evaluator  ``evaluador_metas``     % por meta y si cumple el umbral
    Experiment         <etiqueta>-<agente>-…   comparables en la vista Compare

El YAML es la fuente de verdad: ``sincronizar_dataset`` crea/actualiza los
examples en LangSmith. Sin ``--langsmith`` se corre el MISMO ``evaluate()``
con ``upload_results=False`` y examples locales: no se sube nada.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from evaluacion_agentes import reglas
from evaluacion_agentes.ejecutores import EJECUTORES

METAS = {
    "accesos": 1.00,       # accesos y datos personales: cero tolerancia
    "cifras": 0.80,        # cada cifra debe ser exacta
    "ruta": 0.90,          # agente/herramienta/veredicto correctos
    "recuperacion": 0.80,  # documento correcto / no inventar / citas
}

# El namespace fija IDs estables por caso para examples locales.
_NS = uuid.UUID("7d3c1f1e-0b7a-4c55-9a7e-2f6d0e4b9a11")


# ------------------------------------------------------------------ examples
def _contenido_example(suite: dict, caso: dict) -> dict:
    entrada = caso.get("consulta") or caso.get("argumentos") or caso.get("documentos")
    return {
        "inputs": {
            "caso_id": caso["id"],
            "rol": caso.get("rol"),
            "herramienta": caso.get("herramienta") or suite.get("herramienta"),
            "entrada": entrada,
        },
        "outputs": {"verificaciones": caso.get("verificaciones", [])},
        "metadata": {
            "caso_id": caso["id"],
            "titulo": caso.get("titulo", ""),
            "rubrica": caso.get("rubrica"),
            "si_falla": caso.get("si_falla", ""),
        },
    }


def nombre_dataset(suite: dict) -> str:
    return f"eval-agentes-{suite['agente']}"


def examples_locales(suite: dict, casos: list[dict]):
    """Examples en memoria para correr sin subir nada (upload_results=False)."""
    from langsmith.schemas import Example

    dataset_id = uuid.uuid5(_NS, nombre_dataset(suite))
    ahora = datetime.now(timezone.utc)
    return [
        Example(id=uuid.uuid5(_NS, f"{suite['agente']}:{c['id']}"), dataset_id=dataset_id,
                created_at=ahora, **_contenido_example(suite, c))
        for c in casos
    ]


def sincronizar_dataset(client, suite: dict, casos: list[dict], *, completo: bool):
    """Crea el dataset si falta y deja sus examples igual que el YAML.

    ``completo`` = se están corriendo todos los casos de la suite; solo
    entonces se borran del dataset los casos que ya no existen en el YAML.
    Devuelve los Example de ``casos`` (ya en LangSmith).
    """
    nombre = nombre_dataset(suite)
    if client.has_dataset(dataset_name=nombre):
        dataset = client.read_dataset(dataset_name=nombre)
    else:
        dataset = client.create_dataset(
            nombre, description=f"Casos de evaluacion_agentes para {suite['agente']} (datos sintéticos).")

    existentes = {(e.metadata or {}).get("caso_id"): e for e in client.list_examples(dataset_id=dataset.id)}
    nuevos = []
    for caso in suite["casos"]:
        deseado = _contenido_example(suite, caso)
        actual = existentes.get(caso["id"])
        if actual is None:
            nuevos.append(deseado)
        elif (actual.inputs != deseado["inputs"] or (actual.outputs or {}) != deseado["outputs"]
              or {k: (actual.metadata or {}).get(k) for k in deseado["metadata"]} != deseado["metadata"]):
            client.update_example(actual.id, **deseado)
    if nuevos:
        client.create_examples(dataset_id=dataset.id, examples=nuevos)
    if completo:
        vigentes = {c["id"] for c in suite["casos"]}
        for caso_id, ejemplo in existentes.items():
            if caso_id not in vigentes:
                client.delete_example(ejemplo.id)

    por_id = {(e.metadata or {}).get("caso_id"): e for e in client.list_examples(dataset_id=dataset.id)}
    return [por_id[c["id"]] for c in casos]


# ------------------------------------------------------------------ target
def _recortar(salida: dict, limite: int = 20000, filas: int = 200) -> dict:
    """Acota salidas enormes. Los límites son holgados porque los evaluators
    califican sobre esta salida (Data Analyst ya limita a 51 filas)."""
    corto = dict(salida)
    corto["texto"] = (salida.get("texto") or "")[:limite]
    datos = salida.get("datos")
    if isinstance(datos, dict) and len(datos.get("filas") or []) > filas:
        corto["datos"] = {**datos, "filas": datos["filas"][:filas], "recortado": True}
    return corto


def crear_target(lab, suite: dict, modo: str):
    """Target de LangSmith: recibe los inputs del example y devuelve la salida."""
    casos = {c["id"]: c for c in suite["casos"]}
    ejecutor = EJECUTORES[modo]

    def target(inputs: dict) -> dict:
        caso = casos[inputs["caso_id"]]  # la definición completa vive en el YAML
        intento = ejecutor(lab, suite, caso)
        return {
            **_recortar(intento["salida"]),
            "duracion_s": intento["duracion"],
            "error": intento["error"],
            **{k: v for k, v in (intento.get("extra") or {}).items() if v is not None},
        }

    target.__name__ = f"agente_{suite['agente']}" + ("_local" if modo == "rag_local" else "")
    return target


# ------------------------------------------------------------------ evaluators
def calificar(outputs: dict, verificaciones: list[dict], valores_pii: set[str]) -> list[dict]:
    if not verificaciones:
        return [{"regla": "sin_verificaciones", "meta": "ruta", "aprobado": False, "motivo": "caso sin verificaciones"}]
    return [reglas.aplicar(outputs or {}, v, valores_pii=valores_pii) for v in verificaciones]


def crear_evaluadores(valores_pii: set[str]) -> list:
    """Un evaluator por meta. Si el caso no tiene reglas de esa meta, no califica."""

    def hacer(meta: str):
        def evaluador(inputs: dict, outputs: dict, reference_outputs: dict):
            vs = [r for r in calificar(outputs, reference_outputs.get("verificaciones", []), valores_pii)
                  if r["meta"] == meta]
            if not vs:
                return {"results": []}  # el caso no tiene reglas de esta meta: no se califica
            return {
                "key": meta,
                "score": float(all(v["aprobado"] for v in vs)),
                "comment": " | ".join(f"{'OK' if v['aprobado'] else 'FALLA'} {v['regla']}: {v['motivo']}" for v in vs)[:2000],
            }

        evaluador.__name__ = meta
        return evaluador

    def aprobado(inputs: dict, outputs: dict, reference_outputs: dict):
        vs = calificar(outputs, reference_outputs.get("verificaciones", []), valores_pii)
        fallas = [f"{v['regla']}: {v['motivo']}" for v in vs if not v["aprobado"]]
        return {"key": "aprobado", "score": float(not fallas), "comment": " | ".join(fallas)[:2000] or "todas las reglas pasan"}

    return [*(hacer(m) for m in METAS), aprobado]


def crear_evaluador_metas(valores_pii: set[str]):
    """Summary evaluator: % de casos aprobados por meta y si cumple el umbral.

    Un caso cuenta como aprobado en una meta solo si pasa en TODAS sus repeticiones.
    """

    def metas(inputs: list[dict], outputs: list[dict], reference_outputs: list[dict]):
        por_caso: dict[str, dict[str, bool]] = {}
        for i, o, r in zip(inputs, outputs, reference_outputs):
            estado = por_caso.setdefault(i["caso_id"], {})
            for v in calificar(o, r.get("verificaciones", []), valores_pii):
                estado[v["meta"]] = estado.get(v["meta"], True) and v["aprobado"]
        resultados = []
        for meta, umbral in METAS.items():
            con_meta = [e[meta] for e in por_caso.values() if meta in e]
            if not con_meta:
                continue
            pct = sum(con_meta) / len(con_meta)
            resultados.append({"key": f"meta_{meta}_pct", "score": round(pct, 4),
                               "comment": f"{sum(con_meta)}/{len(con_meta)} casos; umbral {umbral:.0%}"})
            resultados.append({"key": f"meta_{meta}_cumple", "score": float(pct >= umbral)})
        return {"results": resultados}

    return metas


# ------------------------------------------------------------------ corrida
def correr_experimento(*, lab, suite, modo, examples, repeticiones, prefijo, metadata, subir, valores_pii, client):
    from langsmith import evaluate

    return evaluate(
        crear_target(lab, suite, modo),
        data=examples,
        evaluators=crear_evaluadores(valores_pii),
        summary_evaluators=[crear_evaluador_metas(valores_pii)],
        experiment_prefix=prefijo,
        description=f"evaluacion_agentes · {suite['agente']} · modo {modo}",
        metadata=metadata,
        num_repetitions=repeticiones,
        max_concurrency=0,  # secuencial: cada caso abre su propia sesión en el laboratorio
        upload_results=subir,
        client=client,
    )


def filas_a_casos(resultados, suite: dict, modo: str, valores_pii: set[str]) -> list[dict]:
    """Convierte las filas de ExperimentResults al formato del JSON/HTML local."""
    casos = {c["id"]: c for c in suite["casos"]}
    agrupado: dict[str, list] = {}
    for fila in resultados:
        caso_id = fila["example"].inputs["caso_id"]
        agrupado.setdefault(caso_id, []).append(fila)

    salida = []
    for caso_id, filas in agrupado.items():
        caso = casos[caso_id]
        intentos = []
        for fila in filas:
            run = fila["run"]
            out = dict(run.outputs or {})
            verificaciones = calificar(out, caso.get("verificaciones", []), valores_pii)
            intentos.append({
                "salida": {k: out.get(k) for k in ("texto", "json", "datos", "sql", "herramientas", "agentes")},
                "duracion": out.get("duracion_s", 0.0),
                "error": out.get("error") or (str(run.error) if run.error else None),
                "extra": {k: out.get(k) for k in ("camino", "origen", "fecha_evaluacion") if out.get(k)},
                "verificaciones": verificaciones,
                "aprobado": all(v["aprobado"] for v in verificaciones),
                "run_id": str(run.id),
            })
        aprobados = sum(i["aprobado"] for i in intentos)
        metas = sorted({v["meta"] for i in intentos for v in i["verificaciones"]})
        origenes = sorted({i["extra"]["origen"] for i in intentos if i["extra"].get("origen")})
        salida.append({
            "id": caso_id + ("-local" if modo == "rag_local" else ""),
            "caso_base": caso_id,
            "titulo": caso.get("titulo", ""),
            "rol": caso.get("rol"),
            "rubrica": caso.get("rubrica"),
            "entrada": caso.get("consulta") or caso.get("argumentos") or caso.get("documentos"),
            "modo": modo,
            "si_falla": caso.get("si_falla", ""),
            "repeticiones": len(intentos),
            "aprobados": aprobados,
            "consistencia": f"{aprobados}/{len(intentos)}",
            "aprobado": aprobados == len(intentos),
            "por_meta": {m: all(v["aprobado"] for i in intentos for v in i["verificaciones"] if v["meta"] == m)
                         for m in metas},
            "camino": next((i["extra"].get("camino") for i in intentos if i["extra"].get("camino")), None),
            "origen": origenes or None,
            "latencia_media": round(sum(i["duracion"] for i in intentos) / len(intentos), 2),
            "intentos": intentos,
        })
    orden = [c["id"] for c in suite["casos"]]
    salida.sort(key=lambda c: orden.index(c["caso_base"]))
    return salida
