# Evaluación de agentes

Framework para evaluar **cada agente por separado** y luego el **sistema completo**
del asistente bancario multiagente. Corre sobre **LangSmith nativo**
(`langsmith.evaluate`) con **reglas en código** como evaluators (sin juez LLM).
Complementa, sin tocarla, la suite DeepEval por historias de usuario (`deepeval/`).

## Conceptos de LangSmith en este framework

| LangSmith | Aquí |
|---|---|
| **Dataset** | uno por agente: `eval-agentes-data_steward`, `eval-agentes-data_analyst`, … |
| **Example** | un caso del YAML: *inputs* = rol + entrada; *reference outputs* = sus verificaciones |
| **Target** | `experimento.crear_target`: llama al agente dentro del laboratorio aislado |
| **Evaluators** | uno por meta: `accesos`, `cifras`, `ruta`, `recuperacion`, más `aprobado` |
| **Summary evaluator** | `meta_<meta>_pct` y `meta_<meta>_cumple` por experimento |
| **Experiment** | `<etiqueta>-<agente>-xxxx`; se comparan en la vista **Compare** |

El YAML es la fuente de verdad: con `--langsmith` los examples se crean o
actualizan solos. Sin `--langsmith` se corre el **mismo** `evaluate()` con
`upload_results=False` y examples locales: no se sube nada.

> Datos 100% sintéticos. El evaluador copia la base SQLite configurada en
> `proyecto/config/data_connection.yaml` (o en `DATABASE_URL`) a un laboratorio
> temporal aislado.

## Qué se evalúa

| Agente | Casos | Cómo se llama | Qué se mide |
|---|---|---|---|
| Data Steward | DS-01..14 | MCP directo (sus 3 herramientas) | Cifras de calidad exactas, permisos, sin datos personales, aclaraciones e identificadores inválidos |
| Data Analyst | DA-01..11 | MCP `analizar_datos` | Cifras exactas, SQL de solo lectura, alcance por cliente, rechazos. Etiqueta el **camino** (atajo con SQL fijo o LLM) |
| Normatividad RAG | RAG-01..10 | MCP `buscar_normatividad` / `verificar_cita` | Documento correcto, decir «sin evidencia» fuera del corpus, citas. Registra el **origen** (Pinecone / local) y corre además el modo **local forzado** |
| Document Intelligence | DI-01..10 | MCP `evaluar_expediente_micuenta` | Los seis casos originales y cuatro fixtures difíciles; tipo, presencia, vigencia y cumplimiento se verifican por separado |
| Sistema completo | SYS-01..13 | `proyecto.servicio` (misma puerta que la app) | Los **4 escenarios de la rúbrica 3.5** + ruteo a cada agente |

Total: **58 casos** (51 originales, cuatro documentales nuevos y tres Data Steward). Repeticiones por experimento (`num_repetitions`):
**3** en Data Analyst y Sistema (dependen de un LLM), **1** en los demás.

## Metas

| Meta | Umbral | Qué cuenta |
|---|---|---|
| Accesos y datos personales | **100 %** | rechazos, permisos, ninguna fuga de correo/teléfono/RFC/CURP |
| Cifras exactas | **80 %** de casos | cada cifra debe coincidir exacta (montos a 2 decimales) |
| Ruta y herramientas | **90 %** | agente/herramienta correctos, veredicto correcto |
| Recuperación y citas | **80 %** (por origen) | documento correcto, «sin evidencia», citas reales/inventadas |
| Latencia | solo se reporta | media, mediana y máximo |

Un caso **se aprueba** si todas sus verificaciones pasan en **todas** sus
repeticiones. Si pasa algunas veces y otras no, el reporte lo marca como
**Inconsistente** (por ejemplo `2/3`).

## Cómo correrlo

Desde la raíz del repo, con el entorno virtual activo:

```powershell
# Pruebas del propio framework ("evaluar al evaluador")
python -m pytest evaluacion_agentes/pruebas -q -p no:cacheprovider

# Un agente
python -m evaluacion_agentes.correr --agente data_steward --etiqueta prueba

# Todo y subir a LangSmith (corrida oficial)
python -m evaluacion_agentes.correr --agente todos --etiqueta base --langsmith

# Solo algunos casos
python -m evaluacion_agentes.correr --agente data_analyst --casos DA-06,DA-11 --etiqueta prueba
```

Requisitos:
- **Ollama encendido** para `data_analyst` y `sistema` (el script lo comprueba y se detiene si no responde).
- **Pinecone** (llave en el `.env` del proyecto) para Normatividad tal cual; si no hay red, el agente cae al corpus local y el reporte lo marca.
- **LangSmith** (llave en el `.env`) solo si se usa `--langsmith`.

Opciones: `--repeticiones N` (forzar), `--sin-local` (omitir el modo local
de RAG), `--conservar-lab` (no borrar la carpeta temporal),
`--sin-verificar-ollama`.

## Cómo funciona

```
casos/*.yaml ─► referencias.py ─► entorno.py ─► experimento.py: langsmith.evaluate(
 (examples)     (SQL propio:      (laboratorio     target = ejecutores.py  (llama al agente)
                 la BD no          aislado)         evaluators = reglas.py  (califican por meta)
                 cambió)                            summary = metas         (% y cumple) )
                                                        │
                                                        ├─► LangSmith (experimento) — con --langsmith
                                                        └─► resultados/*.json + reporte.py → *.html
```

1. **Respuestas esperadas con SQL propio** (`referencias.py`). No se usa la
   tabla `calidad_hallazgos_esperados` ni el código de los agentes como
   respuesta correcta. Antes de correr se recalculan; si no coinciden con
   los YAML, la corrida **se detiene**.
2. **Laboratorio aislado** (`entorno.py`): copia de la base SQLite configurada
   (mismo hash),
   almacén de identidades temporal y usuarios de prueba:
   - `normal` → cliente 1 (4 cuentas), rol USER de la rúbrica;
   - `normal_2` → cliente 2, solo para probar archivos de otra sesión;
   - `auditor` → **todos** los clientes, permisos `aggregate, audit, governance`, **sin** `pii:*` (ADMIN de la rúbrica).

   No se lee ni se modifica el `.env`, la base real ni las identidades reales.
3. **Ejecutores** (`ejecutores.py`): MCP por STDIO como el grafo; el
   sistema completo por `preguntar_orquestador` / `procesar_adjuntos_chat`,
   con un orquestador nuevo por caso.
4. **Reglas** (`reglas.py`): funciones pequeñas que devuelven
   *aprobado/fallido + motivo* («esperaba 240, obtuvo 238»).
5. **Resultados**: el mismo `evaluate()` produce el experimento en LangSmith
   (con `--langsmith`) y el JSON/HTML local con fecha, commit, hash de la BD,
   modelos y cada intento. Ambos muestran lo mismo.

## Dónde verlo en LangSmith

1. **Datasets & Experiments** → `eval-agentes-<agente>`: los casos (examples).
2. Pestaña **Experiments** del dataset: cada corrida (`base-…`, `mejora-…`, `nube-…`)
   con sus columnas `accesos`, `cifras`, `ruta`, `recuperacion`, `aprobado`
   y las métricas `meta_*` del experimento.
3. Clic en una fila → la salida del agente y el comentario de cada evaluator
   («esperaba 240, obtuvo 238»).
4. Seleccionar dos o más experimentos → **Compare**: el antes y después.

## Ciclo de evaluación

| Corrida | `--etiqueta` | Cuándo |
|---|---|---|
| Base | `base` | sobre `dev` tal cual (commit 8c4c25c) |
| Después de mejoras | `mejora` | cuando el equipo aplique cambios según el diagnóstico |
| Modelos en la nube | `nube` | sobre la rama de arquitectura en la nube |

Se corren **los mismos casos y reglas**, así la comparación es justa. En
LangSmith cada agente tiene su dataset (`eval-agentes-<agente>`) y cada
corrida queda como un experimento comparable.

Solo se versionan en git las corridas oficiales; las de `prueba` y las
parciales (`--casos`) se ignoran.

## Agregar un caso

Añadirlo al YAML del agente con `id`, `titulo`, `rol`, la entrada, `si_falla`
(posible causa, para el diagnóstico) y sus `verificaciones`. Si usa una cifra
de la base, agregar su SQL en `referencias.py` y poner `ref:` en la
verificación. Reglas disponibles: ver `META_DE_REGLA` en `reglas.py`.

## Límites conocidos

- **Fecha**: en producción el expediente depende del día. Esta suite fija
  `fecha_referencia: "2026-11-25"`, tomada del manifest, en un subproceso
  exclusivo de evaluación (`mcp_documentos.py`). Se reutiliza el servidor MCP
  original y su autorización; no se modifica producción ni la firma de tools.
  El comprobante emitido el 2026-11-03 es válido hasta **2027-02-03 inclusive**;
  desde **2027-02-04** excede la antigüedad. OCR no interviene en estos casos.
- **Trazado**: el sistema apaga el trazado interno de LangSmith en sesiones
  autenticadas (`servicio.py`); el experimento muestra entradas, salidas y
  calificaciones, y la evidencia de herramientas sale de la respuesta.
- **No evaluado aún**: Document Intelligence parte 2 (OCR de imágenes y
  preguntas sobre un adjunto con LLM).
- **Juez LLM**: no se usa; queda como posible evaluador secundario calibrado.

## Integración selectiva y reproducción documental

La evaluación visual se mantiene separada de los diez casos documentales:
ver [VALIDACION_VISION.md](VALIDACION_VISION.md). Comprueba transcripción,
reconocimiento, permisos y limitaciones del flujo sin mezclar sus métricas.
Una transcripción correcta no significa que el documento haya sido admitido.
La corrección posterior del filtro de imágenes y el fallo adicional del wrapper
PDF están documentados en [CORRECCION_VISION.md](CORRECCION_VISION.md), sin
sobrescribir la evidencia anterior.
La corrección autorizada posterior del wrapper PDF, las pruebas reales de
una/dos páginas y las limitaciones del expediente constan en
[VALIDACION_PDF_OCR.md](VALIDACION_PDF_OCR.md).
La primera integración posterior de OCR autorizado con las reglas MiCuenta,
sin caché persistente ni cambios de matriz, está documentada en
[INTEGRACION_OCR_EXPEDIENTE.md](INTEGRACION_OCR_EXPEDIENTE.md).

Importado desde `b4db390`, sin resultados históricos ni código productivo.
Los seis casos DI-01..06 conservan sus verificaciones. DI-07..10 reutilizan
los PDF y hashes del manifest: no se regeneran documentos ni embeddings.
En `fechas_opuestas`, reconocer INE y marcarla `PRESENTE` no valida su vigencia:
se exige `cumple: null` e incidencia `NO_VERIFICABLE`. El manifest declara
incertidumbre de admisión, no un contrato idéntico al de cumplimiento.

La base no es una fuente de respuestas para estos PDF, pero la autenticación
actual liga identidades a una SQLite existente. El laboratorio sigue copiando
una base proporcionada a una carpeta temporal privada; nunca la crea ni
modifica su origen. El origen predeterminado se obtiene de la configuraci?n SQLite del proyecto;
`--base-datos` permite elegir expl?citamente otra SQLite existente para el laboratorio.
Para otro origen ya disponible, se debe indicar expresamente:

```powershell
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.correr --agente documentos --base-datos proyecto/bd/banamex.db --etiqueta prueba
```

Sin `--langsmith` no se publican datasets ni trazas. Los resultados incluyen
referencias opacas temporales de documentos: revisar/redactar antes de publicar.
Los cuatro casos nuevos no miden OCR, embeddings ni el chat de Streamlit.
`json_igual` ahora rechaza filtros con cero o múltiples coincidencias, incluso
si las coincidencias duplicadas contienen el mismo valor. La tolerancia
numérica original se conserva; no se amplía ni se usa un juez LLM.
