"""Recalifica la regla sin_pii de una corrida guardada, sin volver a llamar a los agentes.

Uso (desde la raíz del repo):
    python -m evaluacion_agentes.recalificar evaluacion_agentes/resultados/<corrida>.json

Solo recalcula `sin_pii` con la regla actual; las demás verificaciones se
conservan tal como se guardaron. Escribe <corrida>_recalificado.json y
NO modifica el experimento en LangSmith (ahí quedan las calificaciones originales).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from evaluacion_agentes import referencias, reglas
from evaluacion_agentes.entorno import BD_ORIGEN


def recalificar(ruta: Path) -> Path:
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    pii = referencias.valores_pii(BD_ORIGEN)
    cambios = []
    for agente in datos.get("agentes", []):
        for caso in agente.get("casos", []):
            for intento in caso.get("intentos", []):
                for v in intento.get("verificaciones", []):
                    if v.get("regla") != "sin_pii":
                        continue
                    ok, motivo = reglas.sin_pii(intento["salida"], {}, valores_pii=pii)
                    if ok != v["aprobado"]:
                        cambios.append((caso["id"], v["aprobado"], ok))
                    v["aprobado"], v["motivo"] = ok, motivo
                intento["aprobado"] = all(v["aprobado"] for v in intento.get("verificaciones", []))
            caso["aprobados"] = sum(i["aprobado"] for i in caso.get("intentos", []))
            caso["consistencia"] = f"{caso['aprobados']}/{len(caso.get('intentos', []))}"
            caso["aprobado"] = caso["aprobados"] == len(caso.get("intentos", []))
            metas: dict[str, bool] = {}
            for intento in caso.get("intentos", []):
                for v in intento.get("verificaciones", []):
                    metas[v["meta"]] = metas.get(v["meta"], True) and v["aprobado"]
            caso["por_meta"] = metas

    datos["recalificado"] = "sin_pii recalculada con la regla corregida (nombre completo, no palabras sueltas)"
    salida = ruta.with_name(ruta.stem + "_recalificado.json")
    salida.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Intentos con sin_pii cambiada: {len(cambios)}")
    for caso_id, antes, ahora in cambios:
        print(f"  {caso_id}: {'OK' if antes else 'FALLA'} -> {'OK' if ahora else 'FALLA'}")
    print("\n=== Por meta (casos que pasan en todas sus repeticiones) ===")
    for meta in ("accesos", "cifras", "ruta", "recuperacion"):
        casos = [c for a in datos.get("agentes", []) for c in a.get("casos", []) if meta in c.get("por_meta", {})]
        if casos:
            bien = sum(c["por_meta"][meta] for c in casos)
            print(f"  {meta}: {bien}/{len(casos)} = {bien / len(casos):.0%}")
    print("\nCasos:")
    for a in datos.get("agentes", []):
        for c in a.get("casos", []):
            print(f"  [{'OK ' if c['aprobado'] else 'FALLA'}] {c['id']} ({c['consistencia']})")
    print(f"\nGuardado: {salida}")
    return salida


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    recalificar(Path(sys.argv[1]))
