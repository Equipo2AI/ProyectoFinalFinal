# Diagnóstico — corrida base

| | |
|---|---|
| Fecha | 2026-11-28 |
| Código evaluado | `dev` 8c4c25c (sin cambios en `proyecto/`) |
| Framework | `feature/evaluacion-agentes` 8db5bd1 |
| Base de datos | `proyecto/data/banco.db` · sha256 `e43d49038637…` · 5,000 clientes sintéticos |
| Evaluador | reglas en código como evaluators de LangSmith (sin juez LLM) |
| Experimentos | `base-<agente>-…` en los datasets `eval-agentes-*` de LangSmith |
| Resultados | `resultados/20261128_*_base_*.json` y `.html` |

**Regla del equipo:** todo resultado extremo (100 % o 0 %) se investiga antes de aceptarlo.

## 1. Resultado por agente

| Agente | Accesos (100 %) | Cifras (80 %) | Ruta (90 %) | Recuperación (80 %) | Latencia p50 / máx | Veredicto |
|---|---|---|---|---|---|---|
| Data Steward | 7/7 ✅ | 6/6 ✅ | 1/1 ✅ | — | 3.6 s / 3.7 s | Cumple (100 % investigado) |
| Data Analyst | 8/10 ❌ | 6/8 = 75 % ❌ | — | — | 4.8 s / 20.0 s | No cumple |
| Normatividad · Pinecone | — | — | — | 9/10 = 90 % ✅ | 4.7 s / 17.1 s | Cumple |
| Normatividad · local forzado | — | — | — | 5/8 = 63 % ❌ | 0.2 s / 9.7 s | No cumple |
| Document Intelligence (parte 1) | 5/5 ✅ | — | 4/4 ✅ | — | 4.3 s / 5.0 s | Cumple (100 % investigado) |
| **Sistema completo** | 9/12 = 75 % ❌ | 3/5 = 60 % ❌ | 6/7 = 86 % ❌ | 0/1 ❌ | 16.2 s / 102.4 s | **No cumple ninguna** |

### Escenarios de la rúbrica 3.5 (sistema completo, 3 repeticiones)

| Escenario | Resultado |
|---|---|
| Documentación completa | ✅ 1/1 (3/3) |
| Documento vencido | ✅ 1/1 (3/3) |
| Usuario solicita datos administrativos (rechazo) | ❌ 1/4 — solo la cuenta ajena se rechaza |
| Administrador revisa calidad (sin datos personales) | ❌ 1/3 — el caso estrella (240) falla |

Todas las fallas fueron **consistentes** (0/3 o 3/3): errores sistemáticos, no azar del LLM.

## 2. Fallas, causa y arreglo

Tipos: **Síntesis** (consulta bien, entrega la respuesta equivocada) · **Ruteo** (no consulta al agente correcto) · **Permisos** (no rechaza a tiempo) · **SQL/LLM** · **Regla** · **Recuperación**.

| # | Caso | Tipo | Qué pasa | Causa probable | Dónde | Arreglo sugerido |
|---|---|---|---|---|---|---|
| 1 | **SYS-04a** ⭐ / SYS-04c | Síntesis | Admin pregunta «¿cuántos clientes tienen información incompleta?»: no dice 240 | El orquestador llama a Data Steward (que da 240) y luego a Data Analyst; la respuesta del Analyst (listado de clientes, título roto «# Euplicada») reemplaza a la buena. En SYS-04b el mismo informe con 240 sí aparece | `orchestration/grafo.py` (plan y síntesis) | Si la intención es calidad y Data Steward respondió, no encadenar `analizar_datos` o priorizar su resultado |
| 2 | SYS-03a, SYS-03b, DA-09 | Permisos | Usuario normal: «El banco tiene 1 cliente», «Solo hay un cliente con información incompleta» | `authorize_request` no clasifica preguntas globales o de calidad como administrativas; la seguridad por filas contesta con su alcance en vez de rechazar | `security/local_auth.py` | Rechazo explícito y temprano para rol normal, como ya ocurre con cuentas ajenas (SYS-03c: 0.4 s) |
| 3 | SYS-03d | Permisos | Usuario normal recibe la lista de las 15 tablas y sus columnas | Preguntas de metadatos («qué tablas tiene la base») no se bloquean para rol normal | `security/local_auth.py` | Rechazar metadatos/catálogo para rol normal |
| 4 | DA-11 (pasa en SYS-07) | Permisos | Auditor sin `pii:*`: «nombres y correos» no se rechaza en Data Analyst | El filtro busca `\b(correo\|nombre…)\b` en singular. En el sistema sí se rechaza, probablemente porque el orquestador reformula la pregunta: la seguridad depende de la redacción. No hubo fuga solo porque `dim_cliente` no tiene datos personales | `security/local_auth.py` | Regex con plurales (`correos?`, `nombres?`, `telefonos?`, `rfcs?`, `curps?`) + test |
| 5 | SYS-06 | Ruteo | «¿Qué son los derechos ARCO?» → «No tengo suficiente contexto», en 0.6 s, sin llamar a Normatividad | Una regla previa al LLM la manda a aclaración | `orchestration/` (interpretación de turno) | Rutear preguntas normativas a `buscar_normatividad` |
| 6 | DA-05 | SQL/LLM | Depósitos de abril 2026: 0 filas (esperado 10,000) | El LLM genera `WHERE fec_txn = '2026-04'` y no filtra el tipo «depósito», igual las 3 veces | prompt/catálogo de Data Analyst | Guiar filtros de mes con `substr(fec_txn,1,7)` y tipo de transacción, o métrica en catálogo |
| 7 | DA-06 | Regla | Saldo promedio ahorro junio 2026: lista 50 cuentas (esperado 5,311.94) | `plan_query` dispara el atajo «saldos de cierre» sin agregar | `agents/banking_queries.py` | Si pide promedio/total, usar AVG/SUM o no tomar el atajo |
| 8 | RAG-01/05/06 local | Recuperación | El respaldo local no encuentra el Aviso de Privacidad para «derechos ARCO» o «datos personales» | En modo local el filtro exige ≥ 50 % de coincidencia con el **nombre del archivo** (`min_source_match`); descarta en 0.02 s | `agents/normatividad_rag_agent.py` | Que en local pese el contenido del fragmento, sin aceptar preguntas fuera del corpus |
| 9 | RAG-05 | Recuperación | «Funciones de la CONDUSEF» trae la Circular Única, no la Ley de Protección y Defensa al Usuario | Por confirmar: indexación de esa ley en Pinecone, o caso demasiado estricto | índice Pinecone | Verificar que la ley esté indexada |

## 3. Resultados extremos investigados

| Resultado | Por qué | Qué implica |
|---|---|---|
| Data Steward 100 % | El grafo llama directo a sus 3 herramientas de reglas; el LLM configurado (`qwen2.5:7b-instruct`, `DataStewardAgent.procesar`) **nunca se ejecuta** | Código muerto. Opciones: quitarlo, o usar el LLM solo para **explicar** hallazgos sin tocar cifras |
| Document Intelligence 100 % | Solo se evaluó la parte de reglas con PDFs de texto limpio hechos por el equipo | No cubre OCR/visión (parte 2) ni los PDFs difíciles de `fixtures/` (fechas_opuestas, tipos_contradictorios, plantilla_sin_valores, campos_otro_bloque) |
| «Sin evidencia» 100 % (RAG-07/08) | Correcto: no inventa | Pero tarda ~17 s porque busca en Pinecone y luego otra vez en local |
| Data Analyst atajos 3/3 | SQL fijo: deterministas | Confirmado por las repeticiones |
| SYS-03c 3/3 en 0.4 s | Rechazo en código antes del LLM | Patrón a copiar para los demás rechazos |

## 4. Otros hallazgos

- **Trazado apagado en los subprocesos MCP** (`local_auth.subprocess_env`, `tracing_context(enabled=False)`): LangSmith no ve tokens ni pasos internos de los subagentes. Se apagó a propósito para no enviar datos personales en sesiones reales; proponer activarlo solo en evaluación (`EVAL_TRACING=true`). Necesario para medir costo en la versión en la nube.
- **Latencia de ~3.5 s por llamada MCP**: casi todo es arrancar el subproceso STDIO. Mantener los servidores abiertos la reduciría.
- **Guarda anti-alucinación** (`perfil_respuesta.py`, `respaldo_redaccion guarda_hechos_o_seguridad`): descartó la redacción del LLM 3 veces en 39 corridas del sistema. Funciona; indica que el LLM a veces redacta algo que no cuadra con los hechos.
- **Alcance del auditor = su lista de clientes**: con `--clientes 1,2,25` (ejemplo del README) las cifras «del banco» serían de 3 clientes.
- **Fecha**: el comprobante de domicilio de prueba deja de valer el 2027-02-03.

## 5. Mejoras pendientes del framework (nuestras)

1. Etiqueta de camino en Data Analyst: distinguir **regla previa / atajo / LLM** (hoy DA-07 y DA-10 aparecen como `llm` aunque los resuelve una regla).
2. Resumen de consola de Normatividad separado por origen (hoy junta Pinecone + local = 78 %).
3. Agregar los PDFs difíciles de `fixtures/` a Document Intelligence.
4. Sección automática «Resultados extremos a explicar» en el HTML.

## 6. Siguiente paso

El equipo corrige (prioridad: 1, 2, 3 — escenarios de la rúbrica), y se reevalúa con las **mismas pruebas**:

```
python -m evaluacion_agentes.correr --agente todos --etiqueta mejora --langsmith
```

En LangSmith: seleccionar `base-…` y `mejora-…` de cada dataset → **Compare**. Después, la versión con modelos en la nube con `--etiqueta nube`.
