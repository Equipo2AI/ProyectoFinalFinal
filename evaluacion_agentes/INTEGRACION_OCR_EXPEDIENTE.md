# Primera etapa: OCR autorizado en expedientes MiCuenta

Fecha de ejecución: 30 de noviembre de 2026. Rama `integracion/evaluador-documentos`,
base `b4e7094`. Esta etapa conserva los cambios anteriores de visión y del wrapper PDF.

## Fallo reproducido y corrección

Antes de corregir, `test_expediente_pdf_escaneado_reutiliza_lector_ocr_una_vez`
falló: la INE escaneada quedaba `NO_VERIFICABLE` porque la extracción del expediente
forzaba modo texto. El test usa archivo/registro/parser reales y un doble de OCR.

Ahora `extract_requirement_metadata()` solicita modo automático exclusivamente para
PDF. Los demás formatos conservan su modo previo. El lector identifica las páginas
sin texto suficiente y usa visión solo para ellas. Un contexto privado de la llamada
conserva número físico de página, método, modelo, estado y errores; no interpreta los
encabezados generados por el modelo como prueba de procedencia. El texto capturado
vive únicamente durante la extracción, no en el registro ni en una caché.

La autorización sigue comprobándose antes de leer y al terminar, y el contenido
extraído vuelve a pasar por el control de datos. La extracción completa por OCR puede
alimentar el reconocedor existente, pero queda marcada como **OCR no verificado**.
Las reglas, matriz, firmas públicas y códigos existentes no cambian. El aviso existente
del resultado incluye procedencia sin añadir campos públicos a la herramienta.

Un fallo del motor es `ERROR_TECNICO`; una extracción omitida, truncada o insuficiente
no completa el registro. Las fechas contradictorias o ausentes no se inventan. La
bandera conservadora de las consultas documentales generales no se modifica.

## Evaluación real, expectativas fijadas antes de ejecutar

Herramienta: `evaluar_expediente_micuenta`, servidor real mediante MCP STDIO,
instrumentado por `mcp_pdf_diagnostico`. Modelo temporal `qwen2.5vl:7b`.
Se reutilizaron los fixtures existentes; para EO-03/04 se rasterizó en una carpeta
temporal el PNG sintético existente, sin cambiarlo. CURP y domicilio acompañantes
son los PDF nativos existentes. Cada envío incluye deliberadamente una referencia
INE duplicada para comprobar la deduplicación de esa misma evaluación.

| Caso | Antes | Resultado después | Llamadas OCR reales | Tiempo total |
|---|---|---|---:|---:|
| EO-01: una página escaneada legible | La ruta texto no permitía reconocerla | INE `VALIDO_SEGUN_REGLAS`; expediente completo según reglas | 1 | 77.598 s |
| EO-02: dos páginas con registros contradictorios | Sin evaluación OCR en expediente | INE `NO_VERIFICABLE`; no mezcla registros ni completa expediente | 2 | 85.227 s |
| EO-03: fechas opuestas | Sin evaluación OCR en expediente | INE `PRESENTE`, vigencia `NO_VERIFICABLE`, cumple null | 1 | 27.291 s |
| EO-04: vigencia ausente | Sin evaluación OCR en expediente | INE `PRESENTE`, vigencia `NO_VERIFICABLE`, cumple null | 1 | 75.785 s |
| EO-05: expediente PDF nativo | Ruta nativa existente | INE válida según reglas; completo según reglas | 0 | 22.059 s |

Los cinco casos pasaron todos sus controles de transcripción, resultado, procedencia,
modelo y número de inferencias. El multipágina conserva páginas separadas en la
traza. No se ejecutó de nuevo el lote antes de cada corrección ni se ajustaron sus
expectativas después de observarlo. La comparación no certifica transcripciones
arbitrarias fuera de estos ejemplos sintéticos.

Evidencia local ignorada (no subir automáticamente):

- `resultados/expediente_ocr_prueba_EO-01.json`.
- `resultados/expediente_ocr_prueba_EO-02-EO-03-EO-04-EO-05.json`.
- `resultados/20261130_0905_prueba_expediente-ocr_documentos.json`.
- `resultados/vision_prueba_VO-01_etapa1-expediente-ocr.json`.

## Regresiones y seguridad

- Los diez casos DI-01..10 pasaron mediante MCP real, sin modificar sus expectativas.
  Son casos de texto/reglas y permisos; no diez pruebas nuevas de OCR.
- Tres intentos reales contra la herramienta de expediente (otra sesión, ruta no
  registrada y anónimo) devolvieron `ACCESO_DENEGADO`, sin llegar al lector ni a OCR.
- VO-01, imagen autorizada, pasó por MCP y Qwen 7b reales: recuperó los cinco
  campos esperados sin omisiones, fechas inesperadas ni valores inventados según
  la métrica. Esto comprueba conversión de imagen, no un expediente completo de imágenes.
- Ocho pruebas nuevas de expediente con dobles de OCR cubren reutilización dentro
  de una evaluación, contradicción, fecha ausente, texto ilegible, límite de páginas,
  excepción técnica, datos de otra cuenta y PDF nativo. Todas pasaron.
- Las cinco pruebas cercanas del contrato de lector/páginas pasaron. Mantienen
  `incomplete=True` en el consumidor documental general de páginas OCR.
- Una regresión inicial detectó modo automático aplicado también a TXT. Se acotó
  producción a PDF conservando la expectativa anterior, sin cambiar el test.
  La comprobación focalizada posterior pasó (1 prueba).

La SQLite de origen conservó SHA-256
`f73fe6d670741ea4c5d2d8529c033087824960ef0185a53b71663ba40f562471`.
El laboratorio utilizó copia privada temporal y autenticación existente para sus
identidades efímeras. No se publicaron trazas en LangSmith.

## Reproducción y límites

```powershell
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.expediente_ocr --base-datos proyecto/bd/banamex.db --casos EO-01
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.expediente_ocr --base-datos proyecto/bd/banamex.db --casos EO-02,EO-03,EO-04,EO-05
```

El ejecutor no sobrescribe evidencia existente y se detiene ante un fallo. Estos
comandos son para reproducir en otro momento, no una instrucción de repetir ahora.

La configuración productiva continúa apuntando a 3b, ausente en el entorno probado;
7b se usó solo mediante variables temporales de los subprocesos de evaluación.
No se descargaron modelos ni se cambió esa configuración.

No hay caché persistente ni entre procesos: una conversión previa seguida de otra
evaluación, o una nueva evaluación posterior, puede volver a ejecutar OCR. La garantía
medida es una inferencia por página necesaria y referencia única dentro de cada
evaluación. Las reglas de vigencia se recalculan; no se guarda el veredicto.

La completitud operativa no demuestra fidelidad absoluta del OCR: errores plausibles
pueden superar las reglas estructurales. Reconocer y evaluar campos no certifica
autenticidad, titularidad ni aprobación bancaria. No se verificaron navegador,
Streamlit ni el recorrido completo del chat en esta etapa.
