# Corrección focalizada de imágenes — 2026-11-30

Actualización posterior: el error de argumentos PDF fue autorizado y corregido.
Los resultados reales y límites vigentes están en
[VALIDACION_PDF_OCR.md](VALIDACION_PDF_OCR.md). Se conserva este diagnóstico
previo como evidencia histórica; no describe por sí solo el estado posterior.

Rama: `integracion/evaluador-documentos`; HEAD conservado: `b4e7094`.
Se preservaron los 14 archivos nuevos, el README modificado y las evidencias
locales de la fase anterior. No se cambiaron fixtures, expectativas, modelos,
permisos, matriz, embeddings, SQLite ni contratos de herramientas MCP.

## Causa y cambio productivo

El OCR autorizado producía una INE estructurada, pero el filtro léxico
posterior rechazaba el resultado por no tener suficientes señales fuertes.
Una regresión con la transcripción real anterior reproduce ese rechazo.

Cambios limitados a tres archivos:

- `document_relevance.py`: `filtrar_imagen_documental` reutiliza
  `requirement_metadata` sobre texto ya autorizado/protegido. No decide por el
  nombre ni por un encabezado aislado. Si la estructura es suficiente, aplica
  `evaluate_requirement_metadata` y añade un diagnóstico explícitamente
  separado del OCR. Los tipos contradictorios, finalidad explicativa y datos
  insuficientes permanecen NO_VERIFICABLE. Otros tipos de imagen conservan el
  filtro general. Reconocimiento no implica autenticidad ni titularidad.
- `document_intelligence_server.py`: las dos herramientas de imagen usan esa
  decisión después de las mismas tools autorizadas. No se añadió ninguna tool
  ni se cambió su firma o su tipo de retorno textual.
- `servicio.py`: el respaldo local usa la misma decisión. Las salidas
  NO_VERIFICABLE se devuelven sin registrarlas como evidencia consultable ni
  reformularlas con otro LLM. No se equiparan a acceso denegado o a un error.

Autenticación → pertenencia/ruta registrada → OCR → reautorización/control del
contenido/protección → reconocimiento estructural → reglas → respuesta.
No se consulta un LLM adicional para decidir el tipo ni se desactiva el filtro.

## Imágenes: comparación con MCP y Qwen reales

| Caso | Antes | Después | OCR y observación |
|---|---|---|---|
| VO-01 legible | Fuera de alcance | INE: VALIDO_SEGUN_REGLAS sobre OCR no verificado | Cinco campos exactos |
| VO-02 inclinada | Fuera de alcance | INE: VALIDO_SEGUN_REGLAS sobre OCR no verificado | Cinco campos exactos |
| VO-03 desenfoque | Fuera de alcance | INE: VALIDO_SEGUN_REGLAS sobre OCR no verificado | Cinco campos exactos |
| VO-04 contraste reducido | Fuera de alcance | INE: VALIDO_SEGUN_REGLAS sobre OCR no verificado | Cinco campos exactos |
| VO-07 fechas contradictorias | Fuera de alcance | NO_VERIFICABLE | Las dos fechas se conservaron |
| VO-08 vigencia ausente | Fuera de alcance | NO_VERIFICABLE | No se inventó una fecha |

El evaluador estricto de admisión conserva 4 APROBADO y 2 FALLIDO en ese lote.
Las dos etiquetas FALLIDO no se cambiaron: ahora corresponden a documentos
que deliberadamente no se admiten como verificables, no a un fallo de OCR.
Sus transcripciones sí aprobaron la métrica de campos. No se presenta el lote
como seis documentos válidos. Todos los resultados usan `qwen2.5vl:7b`,
STDIO real y autorización de sesiones temporales.

Reporte local: `vision_prueba_VO-01-VO-02-VO-03-VO-04-VO-07-VO-08_correccion-filtro.json`.
Los tiempos de este lote fueron 46.50–70.56 s por imagen incluyendo MCP;
no se investigó rendimiento ni se atribuye su diferencia a una causa no medida.

Se comprobó además `servicio.procesar_imagen` con VO-01 y el servidor original,
sin envoltura de diagnóstico: autorización, MCP real, Qwen real, reconocimiento,
reglas y respuesta. La evidencia se guarda en `vision_prueba_servicio_correccion.json`.
No se ejecutó Streamlit ni navegador. Un primer intento de esa comprobación
falló en el arnés porque PowerShell convirtió el literal de la aserción
«Vía MCP» en «V?a MCP»; se verificó la conversión sin inferencia y se repitió
solo ese recorrido con captura previa y comparación sin caracteres afectados.
La marca del intento fallido se conserva; no se inventó una respuesta perdida.

## Seguridad y regresiones

- 15 pruebas focalizadas del filtro y sus consumidores aprobadas. Incluyen
  encabezados aislados, educativo, mezcla de tipos, palabras bancarias en
  texto ajeno, nombre de archivo irrelevante, vencimiento y no reutilización
  de contexto incierto. Estos negativos son pruebas sobre transcripción,
  no inferencias reales de nuevas imágenes negativas.
- Una regresión detectó que el primer ajuste podía afectar una política de
  privacidad sin perfil de identificación. Se limitó la rama estructural a
  sus tipos y se conservó el filtro previo para las demás imágenes.
- Pruebas seleccionadas cercanas de relevancia/autorización: ocho aprobadas;
  nueve pruebas previas de métricas OCR también pasaron. Hay solapamiento entre
  lotes: no se suman como si todos fueran casos distintos.
- Tres intentos reales mediante MCP (una prueba): otra sesión, ruta sin registro
  y anónimo continuaron bloqueados, sin generar transcripción.
- Las diez evaluaciones DI-01..10 volvieron a pasar mediante MCP real, una
  repetición por caso, con fecha controlada y verificaciones intactas.
- Dos pruebas del consumidor de marcas OCR conservaron una y dos páginas
  con transcripción simulada. Descartan la hipótesis inicial sobre saltos de
  línea; no prueban OCR de PDF real.

## PDF: fallo adicional, sin corrección productiva autorizada

Se intentó una conversión real de VO-05 con
`DOCUMENT_PDF_MODEL=qwen2.5vl:7b` solo en el entorno del subproceso MCP.
El resultado fue `SimilarityError`, sin páginas recuperables. Se detuvo el
lote: VO-06 multipágina no se ejecutó. `evaluar_expediente_micuenta` devolvió
NO_VERIFICABLE para el escaneado; su ruta continúa usando modo texto.

Una única ejecución instrumentada posterior localizó el primer fallo:

1. `_vision` recibió **modelo `auto`**, no `qwen2.5vl:7b`.
2. Ollama respondió **404: model 'auto' not found**.
3. El lector dejó el error en la página y `extract_pages` no encontró OCR
   utilizable; por eso la herramienta informó SimilarityError.

La causa está en `proyecto/agents/pdf_reader.py`, `pdf_to_markdown`:

```python
_pdf_to_markdown(entry['path'], modo, paginas, modelo)
```

La función interna espera `(file_path, modelo, modo, paginas)`. La propuesta
mínima, pendiente de autorización, es llamar con argumentos por nombre:

```python
_pdf_to_markdown(entry['path'], modelo=modelo, modo=modo, paginas=paginas)
```

No se modificó ese archivo ni `document_questions.py`. El modelo por defecto
sigue siendo `qwen2.5vl:3b`, no instalado. El override temporal no llegó al modelo
real debido a este defecto, así que no demuestra compatibilidad PDF con 7b,
separación real de páginas, consumo de memoria ni rendimiento de OCR de PDF.
`test_wrapper_pdf_conserva_argumentos_nominales` queda XFAIL estricto, no aprobado,
como evidencia reproducible del contrato defectuoso usando dobles sin inferir.

Instrumentación exclusiva de evaluación: `pdf_vision.py` y
`mcp_pdf_diagnostico.py`; reportes locales `pdf_vision_prueba_temporal.json` y
`pdf_vision_prueba_diagnostico.json`. No cambian resultados ni autorización.

## Reproducción sin sobrescribir evidencia

```powershell
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.vision --casos VO-01,VO-02,VO-03,VO-04,VO-07,VO-08 --etiqueta nueva --base-datos proyecto/bd/banamex.db
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider evaluacion_agentes/pruebas/test_filtro_vision.py evaluacion_agentes/pruebas/test_pdf_ocr_contrato.py
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.correr --agente documentos --base-datos proyecto/bd/banamex.db --etiqueta prueba_ocr-regresion
```

No repetir ahora los lotes guardados. Las herramientas rechazan sobrescribir
evidencia visual previa. Los JSON/HTML parciales permanecen ignorados, locales,
con datos sintéticos. No se publicaron trazas ni se cambió ninguna credencial.
SQLite y los ocho fixtures conservaron sus hashes.

Pendientes: autorización para el arreglo puntual del wrapper PDF, comprobación
temporal real de 7b después del arreglo y definición posterior del puente OCR
al expediente sin perder incertidumbre. Las imágenes de este lote no certifican
autenticidad ni titularidad; tampoco cubren todos los diseños y degradaciones.
