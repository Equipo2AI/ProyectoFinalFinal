# Wrapper PDF y OCR real — 2026-11-30

Rama conservada: `integracion/evaluador-documentos`; HEAD `b4e7094`.
Los cambios locales de visión y sus evidencias previas permanecen intactos.
No se hicieron staging, commits, cambios de rama ni operaciones remotas.

## Corrección autorizada y alcance

La evidencia anterior `pdf_vision_prueba_diagnostico.json` mostró una petición
a Ollama con modelo **auto**, que respondió 404. La firma interna es
`_pdf_to_markdown(file_path, modelo=None, modo='auto', paginas=None)`;
el wrapper público enviaba `(path, modo, paginas, modelo)`.

Se localizaron la definición y su única llamada productiva. Único cambio
productivo adicional en esta fase, en `pdf_reader.pdf_to_markdown`:

```python
result = _pdf_to_markdown(
    entry['path'], modelo=modelo, modo=modo, paginas=paginas,
)
```

No se cambió ninguna firma, permiso, regla, modelo ni comportamiento ajeno
a la propagación de argumentos. La autorización anterior/posterior y el
contexto de procedencia PDF permanecen iguales.

El test antes XFAIL se ejecutó primero con `--runxfail` y pasó con la corrección.
Solo después se retiró la marca y se ampliaron los casos nominales: OCR con
modelo/rango explícito, auto con valores por defecto y texto con rango.
Una prueba antigua inspeccionaba posiciones del mock y falló por ese cambio
de representación; ahora comprueba los mismos valores por nombre. Sus
comprobaciones de acceso se conservaron. No se alteraron expectativas de
ningún documento para mejorar resultados.

## Comparación antes/después

| PDF | Antes | Después de la corrección | Expediente productivo |
|---|---|---|---|
| VO-05, una página escaneada | OCR solicitaba modelo auto; 404 y SimilarityError | Una página OCR real, campos esperados exactos; 32.90 s incluyendo MCP y comprobación posterior | NO_VERIFICABLE |
| VO-06, dos páginas escaneadas | No ejecutado tras el fallo del primer PDF | Dos páginas OCR reales separadas, campos esperados exactos; 25.74 s incluyendo MCP y comprobación posterior | NO_VERIFICABLE |

Los dos archivos carecen de texto seleccionable, comprobado con pdfplumber
antes de ejecutarlos. Las trazas contienen una llamada `_vision` para VO-05
y dos para VO-06, todas con **qwen2.5vl:7b**, a través de MCP STDIO real.
La instrumentación solo registra las llamadas del servidor original: no
sustituye ni modifica el OCR o la autorización.

Campos transcritos en cada página: Persona `SUJETO FICTICIO NEVADA`, Registro
`ETIQUETA EXPERIMENTAL NO OFICIAL`, Emisión `2026-01-15`, CURP `no incluida`.
La vigencia es `2032-04-18` en VO-05 y en la primera página de VO-06.
La segunda página de VO-06 conserva ambas vigencias contradictorias,
`2030-02-11` y `2034-02-11`. Las comparaciones por página coinciden con el
manifest sin omisiones, sustituciones de fechas ni campos inventados.
La protección de datos omite la línea CURP en la salida protegida de USER;
no se cuenta como fallo del OCR porque la transcripción cruda sí la conserva.

Diagnóstico sobre las transcripciones sintéticas contrastadas: la primera
página cumple la regla de vigencia; la segunda página contradictoria queda
PRESENTE, cumple null y vigencia NO_VERIFICABLE. Es un diagnóstico separado
del evaluador, no un puente nuevo al expediente productivo.

## Distinción de integración

Comprobado realmente: registro temporal → autorización → MCP original
instrumentado → rasterización → Qwen 7b → páginas OCR → control de contenido
y salida protegida. No fue una llamada aislada a Ollama.

También se llamó a `evaluar_expediente_micuenta` con las referencias reales
de ambos escaneos. El backend devuelve NO_VERIFICABLE, porque
`extract_requirement_metadata` mantiene la extracción en **modo texto**.
No se modificó esa decisión ni se inyectó el diagnóstico de OCR como si fuese
el resultado del backend. Por tanto, no se demuestra un expediente escaneado
completo ni se aprueba automáticamente una solicitud bancaria.

El override `DOCUMENT_PDF_MODEL=qwen2.5vl:7b` se envió únicamente a cada
subproceso de conversión. El archivo de modelos y el entorno permanente
conservan **qwen2.5vl:3b**, que sigue sin estar instalado. No se descargó nada.
No hubo errores de compatibilidad, memoria ni timeout en este lote; eso no es
una prueba de capacidad para PDF arbitrarios o muy extensos.

## Regresiones

- Argumentos y marcas de páginas: cinco casos aprobados, sin XFAIL.
- Lote final focalizado: **8 aprobados**, incluyendo esos cinco y las rutas
  cercanas de PDF/imágenes/autorización. No se suman como casos nuevos aparte.
- PDF nativo `ine_completa.pdf`: MCP real recuperó texto y vigencia correcta
  con **cero llamadas a visión**, verificado con instrumentación.
- Imagen VO-01: MCP y Qwen 7b reales, extracción exacta y diagnóstico correcto.
- Acceso a PDF escaneado: una prueba MCP real con tres intentos (otra sesión,
  ruta sin registro y anónimo); todos bloqueados antes del lector/OCR.
- **DI-01..DI-10: 10/10 aprobados** en una ejecución MCP real posterior al cambio,
  con fecha controlada y sus verificaciones intactas.
- Sintaxis, hashes de ocho fixtures y `git diff --check`: correctos.
- SHA-256 de SQLite de origen conservado:
  `f73fe6d670741ea4c5d2d8529c033087824960ef0185a53b71663ba40f562471`.

Las pruebas unitarias de propagación usan dobles explícitos; no cuentan como
OCR real. Los resultados anteriores de 404 y el lote no ejecutado no se borraron.
No se ejecutó navegador ni la suite completa de agentes. No se publicó LangSmith.

## Archivos de esta fase y evidencia

- Producción: `proyecto/agents/pdf_reader.py`, únicamente la llamada nombrada.
- Evaluador: `pdf_vision.py`, etiqueta para no sobrescribir evidencia y captura
  opcional de las etapas reales, ausencia de texto nativo y comparaciones por página.
- Tests: `pruebas/test_pdf_ocr_contrato.py`, `pruebas/test_pdf_mcp_acceso.py` y
  una aserción de `tests/test_document_access.py` adaptada a argumentos nombrados.
- Documentación: este informe y enlaces desde README/CORRECCION_VISION.

Reportes locales ignorados:

- `pdf_vision_prueba_temporal_argumentos-corregidos.json`
- `pdf_vision_prueba_texto_nativo.json`
- `vision_prueba_VO-01_regresion-wrapper-pdf.json`
- `20261130_0837_prueba_wrapper-pdf_documentos.json` y su HTML

Comando del lote real (ya ejecutado, no es necesario repetirlo):

```powershell
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.pdf_vision --base-datos proyecto/bd/banamex.db --modelo qwen2.5vl:7b --etiqueta argumentos-corregidos --instrumentar
```

Pendiente y fuera de esta corrección: decidir la configuración permanente de
OCR y cómo incorporar evidencia OCR con su incertidumbre al expediente.
No se certifican autenticidad, titularidad, legibilidad universal ni aprobación.
