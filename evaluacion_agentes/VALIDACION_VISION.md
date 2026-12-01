# OCR y visión — evaluación focalizada del 30 de noviembre de 2026

Estado inicial: rama `integracion/evaluador-documentos`, HEAD `b4e7094`, limpia.
Solo se añadieron archivos de evaluación; ningún archivo de producción,
configuración de modelos, permisos, matriz, referencia o caché fue modificado.
No se ejecutaron operaciones de Git ni se enviaron trazas a LangSmith.

## Flujo encontrado

Imagen: `servicio.procesar_imagen` → autorización de archivo → MCP STDIO
`extraer_texto_imagen` → `ocr_image` → `_imagen_autorizada` → `_vision` →
Qwen → autorización del contenido → protección de campos →
`filtrar_documento(..., modo='rules')` → respuesta del servicio.

PDF: `pdf_to_markdown` autoriza la referencia y examina cada página.
`_pdf_to_markdown` usa texto nativo si lo encuentra; sin texto suficiente,
`_ocr_pagina` autoriza antes de rasterizar e inferir. El modo `texto` no usa OCR.
`extract_pages` conserva la advertencia de extracción incompleta en páginas
OCR. No se demuestra que una transcripción generativa sea completa.

Concierge usa `extract_requirement_metadata`, que llama a `_read_authorized`
en modo **texto**, sin OCR generativo. No existe en esta ruta una evaluación
automática de un expediente escaneado equivalente al expediente textual.

Modelos efectivos e instalados consultados sin inferencia previa:

- Imagen: `qwen2.5vl:7b`, instalado; inferencia real comprobada.
- PDF: `qwen2.5vl:3b`, configurado en `document_pdf.model`, no instalado.
- Otros disponibles: MiMo, Qwen textual, Llama y BGE; no se utilizaron aquí.
- No se descargó ni sustituyó ningún modelo. Los límites anteriores no
  cambian por tener un modelo de visión instalado.

## Fixtures y expectativas

`fixtures/vision/manifest.json` conserva condiciones, campos esperados y
hashes de ocho archivos ficticios. Imágenes tipográficas simples con marca
SIMULACION, sin logos oficiales, sellos, firmas ni identificadores auténticos.
Fuente Consolas, tamaño 32. PDF de una/dos páginas construidos como imágenes;
se comprobó con pdfplumber que no contienen capa de texto seleccionable.

Campos base: Persona `SUJETO FICTICIO NEVADA`; Registro `ETIQUETA EXPERIMENTAL
NO OFICIAL`; Emisión `2026-01-15`; Vigencia `2032-04-18`; CURP `no incluida`.
VO-07 tiene dos vigencias: `2030-02-11` y `2034-02-11`. VO-08 no tiene vigencia.
Los ocho fixtures y sus expectativas se fijaron antes del lote real.

## Resultados separados por capacidad

| Caso | Entrada y condición | Extracción real | Reconocimiento sobre OCR crudo | Ruta documental completa |
|---|---|---|---|---|
| VO-01 | PNG legible | 5 etiquetas exactas, 11.61 s | INE reconocida | FALLIDO: filtro MCP la rechaza |
| VO-02 | PNG, inclinación 7° | 5 etiquetas exactas, 13.06 s | INE reconocida | FALLIDO: filtro MCP la rechaza |
| VO-03 | PNG, desenfoque gaussiano 1.4 | 5 etiquetas exactas, 11.45 s | INE reconocida | FALLIDO: filtro MCP la rechaza |
| VO-04 | PNG, contraste 0.18 | 5 etiquetas exactas, 11.52 s | INE reconocida | FALLIDO: filtro MCP la rechaza |
| VO-05 | PDF escaneado, 1 página | No ejecutada | No evaluado | BLOQUEADO: falta modelo PDF 3b |
| VO-06 | PDF escaneado, 2 páginas | No ejecutada | No evaluado | BLOQUEADO: falta modelo PDF 3b |
| VO-07 | PNG, vigencias contradictorias | Ambas fechas exactas, 12.58 s | INE reconocida, vigencia incierta | FALLIDO: filtro MCP la rechaza |
| VO-08 | PNG, vigencia ausente | 4 etiquetas exactas y ausencia conservada, 11.60 s | INE reconocida, vigencia no verificable | FALLIDO: filtro MCP la rechaza |

No se observaron valores incorrectos, omisiones de campos presentes ni fechas
inventadas en estas seis transcripciones. Se revisaron también sus textos
completos: reproducen el texto sintético mostrado. La métrica automática de
etiquetas no detecta toda posible invención narrativa; no es una garantía
general. El caso de ausencia cuenta como ausencia correcta, no como una fecha
extraída. No se probó legibilidad extrema ni una distribución realista de INE.

**Importante:** en los JSON locales de esta primera versión, `status` indica
aprobación de **extracción**, no aprobación del flujo. La columna final de esta
tabla separa explícitamente el resultado real de procesamiento documental.
No debe presentarse el lote como seis documentos aceptados.
Se corrigió después la presentación del evaluador: las ejecuciones futuras
separan `extraction_status` de `status` documental. La corrección tiene una
regresión específica, no cambia puntuaciones ni expectativas y no requirió
repetir inferencias. `vision_prueba_resumen_etapas.json` resume los reportes
existentes sin sobrescribirlos: seis extracciones correctas, seis rutas
documentales fallidas y dos PDF bloqueados.

Como diagnóstico offline, aplicar las reglas existentes a los metadatos del
OCR crudo da INE válida según reglas en VO-01..04 y PRESENTE/cumple null con
incidencia NO_VERIFICABLE en vigencia para VO-07..08. Esto **no** equivale a
evaluar imágenes por el expediente productivo, que sigue usando modo texto.
La respuesta protegida efectiva contiene el rechazo de relevancia y no
permite completar requisitos: NO_VERIFICABLE.

## Evidencia real y defecto observado

`mcp_vision.py` envuelve la misma función `_vision` para registrar su salida
en el laboratorio privado; no cambia el prompt, el modelo ni las herramientas.
Así se distingue transcripción original de protección de datos y rechazo.
Los seis casos usan autorización y MCP STDIO reales. Una llamada adicional a
`servicio.procesar_imagen` con VO-01, usando el servidor original sin envoltura,
confirmó vía MCP y estado alerta, con mensaje «Documento fuera de alcance».
No fue una prueba de Streamlit ni de navegador.

Causa localizada: `document_intelligence_server.extraer_texto_imagen` filtra
el OCR protegido con `filtrar_documento(..., modo='rules')`.
En `document_relevance._decision_respaldo`, debe existir al menos una señal
fuerte y puntuación suficiente. INE/identificación son señales débiles; estas
imágenes legibles no cumplen ese criterio. `requirement_metadata` sí reconoce
la estructura de las transcripciones, pero no interviene en esta decisión.
No se modificaron documentos para añadir palabras que evadieran el filtro.
El rechazo afirma que no se guardó el archivo; el registro temporal previo sí
existió y se eliminó al limpiar el laboratorio. Ese texto también debe revisarse.

## Error del evaluador y pruebas

La primera inferencia de VO-01 acabó, pero su puntuación falló porque el nuevo
evaluador importaba `normalize` desde un módulo incorrecto. Cinco pruebas
unitarias reprodujeron ese defecto. Se corrigió solo el evaluador y su captura
de evidencia; no se modificaron expectativas ni fixtures. El manifest registra
la revisión del código. Se conservó el reporte fallido y la repetición tiene
otro nombre. Hubo una inferencia adicional por este error; no cuenta como
evaluación del modelo. No se repitieron los casos para mejorar resultados.

- Métricas, fixtures e instrumentación: **9 pruebas aprobadas** tras corregir
  la importación. Incluyen emisiones/vigencias intercambiadas, campos ausentes,
  invención de fecha y conservación de contradicciones.
- Regresiones cercanas: **8 aprobadas**, permisos de imagen/PDF, rechazo antes
  de rasterizar, anónimo y contratos del evaluador. Los dobles de esas pruebas
  no prueban capacidad OCR.
- MCP real de imágenes: **1 prueba aprobada con 3 intentos**, otra sesión,
  ruta sin registro y anónimo. Los tres devolvieron errores de autorización
  sin producir evidencia de transcripción; inspección de las guardas y
  regresiones con dobles confirman que la denegación precede a `_vision`.
- SQLite de origen conservó su SHA-256; el laboratorio usó una copia privada
  temporal y usuarios aislados, sin cuentas permanentes.

## Reproducción

```powershell
# Preparación solo si no existe manifest; no sobrescribe fixtures.
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.vision --preparar
# Usar una etiqueta nueva: no sobrescribe evidencia anterior.
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.vision --casos VO-01 --etiqueta nueva --base-datos proyecto/bd/banamex.db
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.vision --casos VO-02,VO-03,VO-04,VO-05,VO-06,VO-07,VO-08 --etiqueta nueva --base-datos proyecto/bd/banamex.db
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider evaluacion_agentes/pruebas/test_vision.py
$env:EVAL_VISION_MCP_DB = 'proyecto/bd/banamex.db'
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider evaluacion_agentes/pruebas/test_vision_mcp.py
```

Los reportes `vision_prueba_*.json` están ignorados y permanecen locales.
Pueden contener referencias opacas temporales y transcripciones exclusivamente
sintéticas. No contienen tokens ni contraseñas. No se tocaron experimentos
anteriores ni se publicaron trazas.

## Recomendaciones, requieren autorización para producción

1. Reutilizar reconocimiento estructural autorizado al decidir la pertinencia
   de identificaciones en la ruta de imágenes; no aceptar solo palabras INE.
   Añadir negativos y conservar los controles de protección. Riesgo moderado
   de falsos positivos si se conecta sin respetar finalidad y coherencia.
2. Probar una sustitución temporal y explícita de modelo PDF por el 7b ya
   instalado, si se autoriza. La interfaz `_vision` y los prompts son compatibles,
   pero 7b demanda más recursos que 3b; PDF multipágina requiere medir tiempo
   y memoria. No se cambió configuración ni se hizo esa prueba.
3. Definir cómo conservar procedencia e incertidumbre OCR en los metadatos
   de expediente, antes de habilitar escaneos. Hoy esa ruta usa texto nativo:
   cambiar solo el modelo PDF no basta para demostrar Concierge escaneado.

Pendiente: separación efectiva de registros multipágina, OCR de PDF integrado,
expedientes visuales completos, documentos adversos no tipográficos, escaneos
menos controlados, navegador y rendimiento en condiciones reales. Este lote
no certifica autenticidad, titularidad ni aprobación bancaria.
