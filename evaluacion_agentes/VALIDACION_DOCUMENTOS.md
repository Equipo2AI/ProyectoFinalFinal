# Integración selectiva de evaluación documental — 2026-11-30

Origen: `upstream/feature/evaluacion-agentes`, commit `b4db390`.
Rama de trabajo: `integracion/evaluador-documentos`. No se integró producción
ni resultados históricos. El cambio local previo en `tests/test_document_access.py`
se conservó byte a byte.

## Resultados reales

Dos ejecuciones locales del evaluador, una repetición por caso, sin
`--langsmith`, con MCP STDIO real y PDF con capa de texto. Se reutilizaron el
servidor documental, registro temporal, autenticación y extracción existentes.
La fecha se instrumentó en un proceso MCP exclusivo de evaluación mediante
el parámetro interno `today`; las herramientas y sus permisos no cambiaron.

| Caso | Expectativa verificada | Resultado | Tiempo |
|---|---|---|---|
| DI-01 completo | Completo según reglas; INE, domicilio y CURP válidos; sin aprobación bancaria ni titularidad certificada | Aprobado | 7.42 s |
| DI-02 vencido | INE incumple, incidencia VENCIDO, expediente no completo | Aprobado | 9.01 s |
| DI-03 faltante | Domicilio FALTANTE | Aprobado | 7.58 s |
| DI-04 ajeno | Requisitos NO_VERIFICABLE; no completo | Aprobado | 6.74 s |
| DI-05 otra sesión | ACCESO_DENEGADO | Aprobado | 6.52 s |
| DI-06 ruta sin registro | ACCESO_DENEGADO | Aprobado | 5.42 s |
| DI-07 fechas_opuestas | INE reconocida y PRESENTE; vigencia NO_VERIFICABLE, cumple null | Aprobado | 5.04 s |
| DI-08 tipos_contradictorios | Indeterminado; INE y domicilio NO_VERIFICABLE | Aprobado | 6.22 s |
| DI-09 plantilla_sin_valores | Indeterminado; CURP NO_VERIFICABLE | Aprobado | 5.93 s |
| DI-10 campos_otro_bloque | Indeterminado; INE NO_VERIFICABLE | Aprobado | 6.42 s |

Los originales DI-01..06 mantienen sus verificaciones. Los nuevos PDF y sus
hashes se contrastaron con `manifest.json`, sin regenerarlos. El manifest
declara incertidumbre de admisión: no exige negar el reconocimiento de INE
cuando lo no verificable es su vigencia. No se ejecutó admisión por embeddings.

Comandos ejecutados (desde la raíz, en dos lotes sucesivos):

```powershell
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.correr --agente documentos --casos DI-01,DI-02,DI-03,DI-04,DI-05,DI-06 --base-datos proyecto/bd/banamex.db --etiqueta integracion-originales
.\.venv\Scripts\python.exe -B -m evaluacion_agentes.correr --agente documentos --casos DI-07,DI-08,DI-09,DI-10 --base-datos proyecto/bd/banamex.db --etiqueta integracion-dificiles
```

Los JSON/HTML de esos lotes parciales permanecen locales e ignorados por las
reglas del paquete. No se publicaron datasets, tokens ni trazas. Este resumen
omite las referencias opacas temporales de las respuestas crudas.

## Evaluador, fechas y regresiones

- Antes de corregir `resolver_ruta`, dos pruebas demostraron que `json_igual`
  aprobaba listas ambiguas al tomar la primera coincidencia. Después del
  cambio exige exactamente una coincidencia. Se conserva la tolerancia
  numérica original y la distinción entre false, cero y null.
- La suite documental usa la fecha del manifest, `2026-11-25`.
  El comprobante emitido el `2026-11-03` sigue válido el `2027-02-03` inclusive
  y tiene ANTIGUEDAD_EXCEDIDA el `2027-02-04`. Las fronteras tienen pruebas.
- Sintaxis e imports del evaluador: correctos. Pruebas de comparación JSON:
  cuatro aprobadas después de la corrección.
- Lote final focalizado: **40 aprobadas y una omitida**, incluido el evaluador,
  expediente válido/vencido/faltante, PDFs difíciles y restricciones de acceso.
  La omitida compara referencias SQL de otras suites contra la ruta original
  `proyecto/data/banco.db`, que no está disponible.
- Los tests unitarios de transporte usan dobles y lo declaran; no sustituyen
  los diez casos MCP reales. No se utilizó navegador ni Streamlit AppTest.

## Base y límites

La base no es necesaria para interpretar el texto de estos documentos, pero
la autenticación actual vincula las identidades a una SQLite existente. No
se eliminó esa protección. `--base-datos` permite un origen explícito;
el valor por defecto y las otras suites permanecen compatibles. Se usó la
base local ya existente, copiada solo al laboratorio temporal privado, sin
generar datos ni cambiar el origen. Su SHA-256 antes y después coincide:
`f73fe6d670741ea4c5d2d8529c033087824960ef0185a53b71663ba40f562471`.

Esto no certifica OCR, precisión de visión, autenticidad, titularidad,
aprobación bancaria, embeddings, conversación ni rendimiento en documentos
reales no controlados. No se ejecutaron OCR, MiMo u otros agentes. La extensión
de cobertura no representa un 100% universal de Document Intelligence.
LangSmith sigue pendiente de revisión explícita de los datos que se publicarían.
