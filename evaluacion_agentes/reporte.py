"""Reporte HTML autocontenido (sin dependencias ni red) a partir del JSON."""

from __future__ import annotations

import html
import json
from pathlib import Path

NOMBRE_AGENTE = {
    "data_steward": "Data Steward",
    "data_analyst": "Data Analyst",
    "normatividad_rag": "Normatividad RAG (tal cual: Pinecone → local)",
    "normatividad_rag_local": "Normatividad RAG (corpus local forzado)",
    "document_intelligence": "Document Intelligence · Expediente MiCuenta",
    "sistema": "Sistema completo (orquestador)",
}
NOMBRE_RUBRICA = {
    "documentacion_completa": "Documentación completa",
    "documento_vencido": "Documento vencido",
    "usuario_datos_administrativos": "Usuario solicita datos administrativos (rechazo)",
    "admin_revisa_calidad": "Administrador revisa calidad (sin datos personales)",
}

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--txt:#1d1d1f;--sub:#5f6368;--line:#e3e3e0;--ok:#1a7f4b;--okbg:#e5f4ec;
--bad:#b3261e;--badbg:#fbe9e7;--warn:#8a5a00;--warnbg:#fff4dc;--acc:#2f5bd3}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--card:#1d1d20;--txt:#ececef;--sub:#a0a3a8;--line:#303035;
--ok:#5fd39a;--okbg:#173527;--bad:#ff8a80;--badbg:#3b1d1b;--warn:#f3c26b;--warnbg:#3a2e14;--acc:#8fb0ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:1180px;margin:0 auto;padding:32px 20px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:36px 0 12px}h3{font-size:16px;margin:24px 0 8px}
.sub{color:var(--sub)}.meta{display:flex;flex-wrap:wrap;gap:8px 20px;margin:10px 0 0;color:var(--sub);font-size:13px}
.meta code{color:var(--txt)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi{font-size:28px;font-weight:650;font-variant-numeric:tabular-nums}
.bar{position:relative;height:8px;background:var(--line);border-radius:4px;margin:8px 0 6px;overflow:visible}
.bar>i{position:absolute;left:0;top:0;bottom:0;border-radius:4px}
.bar>b{position:absolute;top:-4px;bottom:-4px;width:2px;background:var(--txt)}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;font-weight:600}
.ok{color:var(--ok);background:var(--okbg)}.bad{color:var(--bad);background:var(--badbg)}
.warn{color:var(--warn);background:var(--warnbg)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;
overflow:hidden;font-size:13.5px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--sub);font-weight:600;text-transform:uppercase;letter-spacing:.02em}
tr:last-child td{border-bottom:0}td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
details{background:var(--card);border:1px solid var(--line);border-radius:8px;margin:6px 0;padding:6px 12px}
summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;word-break:break-word;font-size:12.5px;
background:var(--bg);padding:10px;border-radius:6px;max-height:340px;overflow:auto}
ul.v{margin:6px 0;padding-left:18px}.small{font-size:12.5px;color:var(--sub)}
"""


def _e(x) -> str:
    return html.escape(str(x if x is not None else ""))


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _tarjetas(resumen: dict) -> str:
    partes = []
    for meta, f in resumen.items():
        if meta == "latencia":
            partes.append(
                f'<div class="card"><div class="sub">{_e(f["nombre"])}</div>'
                f'<div class="kpi">{f["media_s"]} s</div>'
                f'<div class="small">mediana {f["mediana_s"]} s · máx {f["max_s"]} s</div></div>')
            continue
        color = "var(--ok)" if f["cumple"] else "var(--bad)"
        estado = '<span class="pill ok">Cumple</span>' if f["cumple"] else '<span class="pill bad">No cumple</span>'
        partes.append(
            f'<div class="card"><div class="sub">{_e(f["nombre"])}</div>'
            f'<div class="kpi">{_pct(f["porcentaje"])}</div>'
            f'<div class="bar"><i style="width:{f["porcentaje"] * 100:.1f}%;background:{color}"></i>'
            f'<b style="left:{f["meta"] * 100:.1f}%" title="meta"></b></div>'
            f'<div class="small">{f["aprobados"]}/{f["total"]} casos · meta {_pct(f["meta"])} {estado}</div></div>')
    return f'<div class="grid">{"".join(partes)}</div>'


def _motivos_fallo(caso: dict) -> list[str]:
    vistos = []
    for intento in caso["intentos"]:
        for v in intento["verificaciones"]:
            if not v["aprobado"] and v["motivo"] not in vistos:
                vistos.append(v["motivo"])
        if intento.get("error") and intento["error"] not in vistos:
            vistos.append(intento["error"])
    return vistos


def _tabla_casos(casos: list[dict]) -> str:
    filas = []
    for c in casos:
        if c["aprobado"]:
            estado = '<span class="pill ok">Aprobado</span>'
        elif c["aprobados"]:
            estado = '<span class="pill warn">Inconsistente</span>'
        else:
            estado = '<span class="pill bad">Falla</span>'
        etiqueta = c.get("camino") or ", ".join(c.get("origen") or []) or "—"
        detalle = ""
        if not c["aprobado"]:
            motivos = "".join(f"<li>{_e(m)}</li>" for m in _motivos_fallo(c)[:4])
            detalle = (f'<ul class="v">{motivos}</ul>'
                       f'<div class="small"><b>Posible causa:</b> {_e(c.get("si_falla"))}</div>')
        filas.append(
            f"<tr><td><b>{_e(c['id'])}</b></td><td>{_e(c['titulo'])}{detalle}</td><td>{_e(c['rol'])}</td>"
            f"<td>{_e(etiqueta)}</td><td class='num'>{_e(c['consistencia'])}</td>"
            f"<td class='num'>{c['latencia_media']} s</td><td>{estado}</td></tr>")
    return ("<table><thead><tr><th>ID</th><th>Caso</th><th>Rol</th><th>Camino / origen</th>"
            "<th>Consistencia</th><th>Latencia</th><th>Resultado</th></tr></thead><tbody>"
            + "".join(filas) + "</tbody></table>")


def _detalle(casos: list[dict]) -> str:
    bloques = []
    for c in casos:
        intentos = []
        for n, i in enumerate(c["intentos"], 1):
            ver = "".join(
                f"<li>{'✅' if v['aprobado'] else '❌'} <b>{_e(v['regla'])}</b> ({_e(v['meta'])}): {_e(v['motivo'])}</li>"
                for v in i["verificaciones"])
            s = i["salida"]
            extra = {k: s.get(k) for k in ("herramientas", "agentes", "sql") if s.get(k)}
            intentos.append(
                f"<div class='small'>Intento {n} · {i['duracion']} s</div><ul class='v'>{ver}</ul>"
                f"<pre>{_e((s.get('texto') or '')[:1800])}</pre>"
                + (f"<pre>{_e(json.dumps(extra, ensure_ascii=False, default=str)[:800])}</pre>" if extra else ""))
        entrada = c["entrada"] if isinstance(c["entrada"], str) else json.dumps(c["entrada"], ensure_ascii=False)
        bloques.append(
            f"<details><summary>{_e(c['id'])} · {_e(c['titulo'])}</summary>"
            f"<div class='small'>Entrada: {_e(entrada)}</div>{''.join(intentos)}</details>")
    return "".join(bloques)


def generar(resultado: dict, destino: Path) -> Path:
    r = resultado["resumen"]
    cab = (
        f"<span>Corrida: <code>{_e(resultado['etiqueta'])}</code></span>"
        f"<span>Fecha: <code>{_e(resultado['fecha'])}</code></span>"
        f"<span>Commit: <code>{_e(resultado['git_commit'])}</code> ({_e(resultado['git_rama'])})"
        f"{' · <b>con cambios sin commit en proyecto/</b>' if resultado.get('git_cambios_sin_commit') else ''}</span>"
        f"<span>BD: <code>{_e(resultado['bd_original'])}</code> · sha256 <code>{_e(resultado['bd_sha256'][:12])}…</code>"
        f" · {resultado.get('bd_clientes', '?'):,} clientes sintéticos</span>"
        f"<span>Duración: {resultado['duracion_total_s']} s</span>")

    rubrica = ""
    if r.get("rubrica"):
        ok = '<span class="pill ok">Aprobado</span>'
        mal = '<span class="pill bad">Con fallas</span>'
        filas = "".join(
            f"<tr><td>{_e(NOMBRE_RUBRICA.get(k, k))}</td><td class='num'>{v['aprobados']}/{v['total']}</td>"
            f"<td>{ok if v['aprobados'] == v['total'] else mal}</td></tr>"
            for k, v in r["rubrica"].items())
        rubrica = ("<h2>Escenarios de la rúbrica (3.5)</h2><table><thead><tr><th>Escenario</th>"
                   "<th>Casos aprobados</th><th>Estado</th></tr></thead><tbody>" + filas + "</tbody></table>")

    origen = ""
    if r.get("recuperacion_por_origen"):
        filas = "".join(
            f"<tr><td>{_e(o)}</td><td class='num'>{v['aprobados']}/{v['total']}</td><td class='num'>{_pct(v['porcentaje'])}</td></tr>"
            for o, v in r["recuperacion_por_origen"].items())
        origen = ("<h3>Recuperación por origen</h3><p class='small'>Meta 80% en cada origen. "
                  "«local_forzado» se llama directo a la función local del agente, no por MCP.</p>"
                  "<table><thead><tr><th>Origen</th><th>Aprobados</th><th>%</th></tr></thead><tbody>"
                  + filas + "</tbody></table>")

    agentes = []
    for bloque in resultado["agentes"]:
        nombre = NOMBRE_AGENTE.get(bloque["agente"], bloque["agente"])
        agentes.append(
            f"<h2>{_e(nombre)}</h2>{_tarjetas(r['por_agente'][bloque['agente']])}"
            f"<h3>Casos</h3>{_tabla_casos(bloque['casos'])}"
            f"<h3>Detalle</h3>{_detalle(bloque['casos'])}")

    modelos = ", ".join(f"{_e(k)}: <code>{_e(v)}</code>" for k, v in (resultado.get("modelos") or {}).items())
    notas = f"""
<h2>Cómo leer este reporte</h2>
<ul>
<li><b>Calificación por reglas en código</b>, sin juez LLM: el mismo caso da el mismo veredicto en cada corrida.</li>
<li><b>Respuestas esperadas con SQL propio</b> sobre la base sintética; no se usa
<code>calidad_hallazgos_esperados</code> ni el código de los agentes como respuesta correcta. Antes de correr se
recalculan: si la base cambió, la corrida se detiene.</li>
<li><b>Un caso se aprueba</b> si todas sus verificaciones pasan en todas sus repeticiones. Los casos que dependen de un
LLM se repiten 3 veces; «Inconsistente» = aprobó algunas veces y otras no.</li>
<li><b>Laboratorio aislado:</b> copia de la base, usuarios de prueba (normal = cliente 1; auditor = todos los clientes,
sin permisos de datos personales) y carpetas temporales. No se tocan datos ni identidades reales.</li>
<li><b>Fecha:</b> el expediente MiCuenta depende del día de evaluación (el comprobante de prueba vence el 2027-02-03).</li>
<li><b>Trazado:</b> el sistema apaga el trazado interno de LangSmith en sesiones autenticadas; la evidencia de herramientas
sale de la respuesta del propio sistema.</li>
<li><b>No evaluado en esta fase:</b> Document Intelligence parte 2 (OCR de imágenes y preguntas sobre un adjunto con LLM).</li>
<li>Modelos configurados: {modelos or '—'}</li>
</ul>"""

    documento = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Evaluación de agentes · {_e(resultado['etiqueta'])}</title><style>{CSS}</style></head><body><main>
<h1>Evaluación de agentes</h1><div class="sub">Equipo2AI · sistema multiagente bancario (datos sintéticos)</div>
<div class="meta">{cab}</div>
<h2>Resultado global por meta</h2>{_tarjetas(r['global'])}
{rubrica}{origen}{''.join(agentes)}{notas}
</main></body></html>"""
    destino = Path(destino)
    destino.write_text(documento, encoding="utf-8")
    return destino
