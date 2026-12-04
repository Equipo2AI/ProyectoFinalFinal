# KEI GPT — Asistente bancario multiagente

> Prototipo académico con datos sintéticos. No es un sistema bancario de producción y no debe conectarse a datos reales.

KEI GPT (Knowledge Engine for Intelligent Governance, Processing & Traceability) es un asistente conversacional que recibe preguntas y archivos, los dirige al especialista adecuado y muestra la respuesta junto con la traza de herramientas y evidencia. La aplicación se ejecuta localmente con Streamlit; los agentes y sus herramientas se conectan mediante LangGraph y servidores MCP.

## Contenido

- [Qué puede hacer](#qué-puede-hacer)
- [Arquitectura y recorrido de una consulta](#arquitectura-y-recorrido-de-una-consulta)
- [Requisitos](#requisitos)
- [Instalación paso a paso en Windows](#instalación-paso-a-paso-en-windows)
- [Crear la base de datos sintética](#crear-la-base-de-datos-sintética)
- [Crear usuarios e iniciar sesión](#crear-usuarios-e-iniciar-sesión)
- [Arrancar la aplicación](#arrancar-la-aplicación)
- [Cómo usar el asistente](#cómo-usar-el-asistente)
- [Agentes y modelos](#agentes-y-modelos)
- [Archivos adjuntos](#archivos-adjuntos)
- [Configuración](#configuración)
- [Seguridad y privacidad](#seguridad-y-privacidad)
- [Pruebas y evaluaciones](#pruebas-y-evaluaciones)
- [Estructura del repositorio](#estructura-del-repositorio)
- [Solución de problemas](#solución-de-problemas)
- [Límites conocidos](#límites-conocidos)
- [Documentación relacionada](#documentación-relacionada)


## Evaluaciones y referencias

Se proporciona acceso, mediante enlaces a las evaluaciones de las 11 historias de usuario, así como a las referencias utilizadas en el proyecto. Esto permite consultar las evidencias, verificar los resultados y conocer las fuentes que respaldan el desarrollo de KEI GPT.

https://docs.google.com/document/d/1R3xyuC2urmM20Wtfwmb_bKZ1yFSqHe9iILSXaxrX0eo/edit?usp=sharing
https://docs.google.com/document/d/1MtcB9ZOEm7UPr-ubFaiRGRGp4k7sECn_HxCf66yzHaw/edit?usp=sharing




## Qué puede hacer

- Consultar métricas bancarias sintéticas con permisos y alcance por cliente.
- Inspeccionar metadatos y calidad de datos, devolviendo conteos agregados.
- Buscar evidencia en documentos de gobierno y normatividad; citar las fuentes disponibles.
- Leer imágenes y documentos adjuntos dentro de los límites configurados.
- Mostrar qué especialistas y herramientas participaron en cada respuesta.
- Mantener el historial de chat de la sesión actual; no ofrece memoria conversacional persistente entre sesiones.

El sistema no realiza transferencias, no modifica las tablas por una instrucción del chat y no determina decisiones bancarias reales.

## Arquitectura y recorrido de una consulta

El sistema está separado en cuatro capas. Las flechas muestran quién entrega el trabajo a quién; los especialistas no se invocan entre sí. Todos reciben el mismo estado de la consulta a través del orquestador LangGraph.

```mermaid
flowchart LR
  subgraph P[1. Presentación y sesión · local]
    U[Usuario] --> UI[Streamlit<br/>login · chat · adjuntos · traza]
    UI --> AUTH[Autenticación local<br/>rol · permisos · identidad]
    AUTH --> S[Servicio de sesión<br/>consulta · historial del turno<br/>contexto autorizado]
  end

  subgraph O[2. Orquestación · local]
    S --> I[Interpretar consulta]
    I -->|falta información| CL[Aclarar o responder directamente]
    I -->|consulta suficiente| PL[Planear capacidades]
    PL --> EX[Ejecutar especialistas]
    EX --> V[Verificar resultados<br/>reintento acotado si aplica]
    V --> SY[Sintetizar y redactar]
    CL --> UI
    SY --> UI
  end

  subgraph A[3. Especialistas y herramientas · local]
    EX --> DS[Data Steward<br/>metadatos · calidad · gobierno]
    EX --> DA[Data Analyst<br/>métricas · consultas SQL · gráficas]
    EX --> RAG[Normatividad RAG<br/>recuperación · evidencia · citas]
    EX --> DOC[Document Intelligence<br/>OCR · imágenes · documentos]
    DS <-->|MCP STDIO| MDS[Servidor MCP Data Steward]
    DA <-->|MCP STDIO| MDA[Servidor MCP Data Analyst]
    RAG <-->|MCP STDIO| MR[Servidor MCP Normatividad]
    DOC <-->|MCP STDIO| MD[Servidor MCP Documentos]
  end

  subgraph D[4. Datos, modelos y servicios]
    DB[(SQLite<br/>datos sintéticos)]
    LOCAL[Ollama local<br/>modelos definidos en models.yaml]
    CORPUS[Corpus local<br/>data_governance_files]
    PC[Pinecone<br/>opcional / remoto]
    FILES[Adjuntos autorizados<br/>almacenamiento local temporal]
    MDS --> DB
    MDA --> DB
    DS -. inferencia .-> LOCAL
    DA -. inferencia .-> LOCAL
    RAG -. inferencia .-> LOCAL
    DOC -. OCR / visión .-> LOCAL
    MR --> CORPUS
    MR -. recuperación remota opcional .-> PC
    MD --> FILES
  end
```

### Qué ocurre, paso a paso

1. **Inicio de sesión.** Streamlit autentica contra las identidades locales creadas por el operador. La identidad incluye rol, permisos y alcance de cliente. El modo visual de demostración no omite el login ni concede acceso a datos.
2. **Recepción de la consulta.** La interfaz entrega la pregunta, el historial permitido de la sesión y, si se adjuntó, el identificador del documento autorizado. El archivo se vincula a la identidad y a la sesión.
3. **Interpretación y planeación.** LangGraph interpreta la intención, conserva el contexto conversacional disponible y decide qué especialistas deben participar. Si la pregunta es ambigua, puede pedir aclaración; si está fuera del alcance financiero, puede rechazarla.
4. **Ejecución por MCP.** El orquestador invoca las herramientas del especialista adecuado mediante un servidor MCP local por `stdio`. No necesitas abrir ni configurar los procesos MCP manualmente. Los controles críticos vuelven a validarse en las herramientas y en el backend.
5. **Verificación y respuesta.** LangGraph revisa si hay resultados suficientes; puede reintentar de forma acotada una ruta fallida. Después sintetiza y redacta una respuesta. Streamlit presenta respuesta, especialista, fuentes, duración y traza.

### Responsabilidad de cada especialista

| Componente | Para qué sirve | Datos y controles principales |
|---|---|---|
| **Orquestador LangGraph** | Interpreta, planea, ejecuta, verifica y reúne resultados. Mantiene el estado compartido de ese turno. | No debe inventar permisos: usa la identidad autorizada y evidencia de las herramientas. |
| **Data Steward** | Inspecciona esquemas y reporta problemas de calidad como faltantes, duplicados o IDs repetidos. | Devuelve principalmente metadatos y conteos agregados; requiere permiso `governance`. |
| **Data Analyst** | Responde preguntas cuantitativas, consulta métricas, valida SQL de lectura y genera gráficas. | SQLite sintética; el backend aplica controles de rol, PII y alcance por cliente/fila. |
| **Normatividad RAG** | Recupera pasajes de gobierno, políticas y normatividad, y permite verificar citas. | Usa el corpus local; Pinecone puede aportar recuperación remota si está configurado. |
| **Document Intelligence** | Lee imágenes y archivos adjuntos, extrae texto y prepara contexto temporal para preguntas sobre el archivo. | Revalida identidad y autorización en MCP; OCR y visión corren con Ollama local; la extracción no certifica autenticidad. |

### Qué significa “local” y qué es externo

- **Local:** Streamlit, autenticación, LangGraph, servidores MCP `stdio`, SQLite, corpus local, adjuntos autorizados y modelos ejecutados por Ollama.
- **Opcional y remoto:** Pinecone para recuperación normativa y LangSmith para trazas si se configura. Pinecone no es necesario para usar la recuperación local. LangSmith no participa en las respuestas.
- **Modelos de nube:** esta versión del proyecto configura los agentes con `provider: ollama` en `proyecto/config/models.yaml`; no usa OpenAI para generar respuestas. Cambiar a nube requeriría una implementación y configuración distintas.

Las herramientas MCP se lanzan automáticamente por el proceso de la aplicación cuando se necesitan. **No hace falta abrir un proceso MCP por separado.** El historial visible corresponde a la sesión de Streamlit; no es memoria persistente entre sesiones.

### Flujo de documentos adjuntos

Los archivos adjuntos siguen una ruta separada de la recuperación normativa. Esto permite controlar quién puede leer cada archivo y evita tratar el texto enviado por el navegador como evidencia suficiente de autorización.

```mermaid
flowchart LR
  UP[Subida en Streamlit] --> ID[Registro ligado a identidad y sesión]
  ID --> AUTH[Validación de acceso en Document Intelligence MCP]
  AUTH --> EXT[Extracción local<br/>MarkItDown · texto PDF]
  EXT --> OCR[OCR local<br/>Qwen2.5-VL si PDF escaneado]
  OCR --> ADMIT[Admisión de tipo documental<br/>embeddings locales + referencias calibradas]
  EXT --> ADMIT
  ADMIT -->|aceptado| CTX[Contexto autorizado temporal<br/>fragmentos por página]
  ADMIT -->|rechazado o indeterminado| STOP[No habilitar preguntas<br/>explicar el motivo]
  CTX --> Q[Pregunta sobre el adjunto]
  Q --> RET[Recuperar fragmentos pertinentes]
  RET --> ORQ[Orquestador sintetiza con evidencia]
```

El flujo solo puede comparar el archivo con las referencias locales que haya preparado el operador. Si ese conjunto falta o la calibración no permite distinguir documentos válidos de los ejemplos negativos, la admisión falla de forma cerrada. Un resultado aceptado permite consultar el contenido; **no demuestra que el documento sea auténtico, oficial, vigente ni que pertenezca al usuario**. Los embeddings de los fragmentos de consulta viven en el proceso de la sesión MCP y no se guardan como índice global ni se envían a Pinecone.

### Herramientas MCP y límites de confianza

MCP es el protocolo que conecta al orquestador con las herramientas de cada especialista. En esta aplicación los servidores son procesos locales de entrada/salida estándar (`stdio`), iniciados cuando una ruta los necesita. El modelo puede proponer qué herramienta usar, pero cada servidor y backend vuelve a comprobar los permisos y valida la operación.

| Servidor MCP | Herramientas representativas | Componente al que accede |
|---|---|---|
| Data Steward | `inspeccionar_dataset`, `validar_calidad_datos`, `evaluar_calidad` | Esquema y controles de calidad sobre SQLite. |
| Data Analyst | `analizar_datos`, `validar_sql`, `ejecutar_consulta`, `consultar_metrica`, `graficar_consulta` | Backend SQL de solo lectura con permisos y alcance por identidad. |
| Normatividad RAG | `buscar_normatividad`, `buscar_evidencia`, `verificar_cita` | Recuperación híbrida sobre Pinecone opcional y corpus local; verificación de citas. |
| Document Intelligence | `convertir_documento_markdown`, `validar_tipo_documental`, `preparar_documento_consultable` y herramientas de imagen | Archivos autorizados, extracción/OCR, admisión y contexto temporal por sesión. |

La interfaz mejora la experiencia, pero no es la única frontera de seguridad: el backend SQL y los servidores MCP también revisan acceso. El registro local de usuarios es para desarrollo académico en una máquina local; no sustituye un proveedor de identidad corporativo ni una autenticación de producción.

## Requisitos

- Windows 10/11, macOS o Linux.
- Git para clonar el repositorio.
- Python 3.12 o posterior. `uv` crea y administra el entorno virtual del proyecto.
- Ollama instalado y ejecutándose localmente. Los modelos se descargan aparte y ocupan varios GB.
- Conexión a Internet para instalar paquetes y descargar los modelos la primera vez.
- Espacio libre y memoria suficientes para los modelos. La velocidad depende mucho de la RAM, GPU y del modelo que esté cargado.

**Modelos actuales:** `proyecto/config/models.yaml` configura Ollama local para los agentes. En esta configuración no se requiere una clave de OpenAI ni se activa un proveedor de nube.

### Instalar herramientas en Windows

1. Instala Git y `uv` siguiendo sus instaladores oficiales.
2. Instala Ollama y abre la aplicación de Ollama. En muchos equipos queda ejecutándose en segundo plano. Si no está activo, abre otra terminal y ejecuta `ollama serve`.
3. Abre PowerShell en la carpeta del repositorio. Todos los comandos de las siguientes secciones se ejecutan desde esa carpeta, la que contiene `pyproject.toml`.

En macOS/Linux también se puede usar `uv`; las instrucciones de base de datos, configuración y aplicación son las mismas, sustituyendo las rutas propias de PowerShell cuando corresponda.

## Instalación paso a paso en Windows

### 1. Clonar el repositorio

Si todavía no tienes una copia local:

```powershell
git clone https://github.com/Equipo2AI/ProyectoFinalFinal.git
cd ProyectoFinalFinal
```

Si ya tienes el repositorio, entra en su carpeta en PowerShell:

```powershell
cd C:\Users\Admin\Documents\PryectoAI\ProyectoFinalFinal
```

Comprueba que estás en la raíz. Este comando debe mostrar `pyproject.toml` y `README.md`:

```powershell
Get-ChildItem
```

### 2. Instalar las dependencias de Python

```powershell
uv sync
```

Espera a que termine. `uv` crea `.venv` y descarga las dependencias descritas en `pyproject.toml`. Si también vas a ejecutar las pruebas DeepEval, instala el grupo de desarrollo:

```powershell
uv sync --all-groups
```

### 3. Crear el archivo de configuración local

`.env.example` es una plantilla sin claves privadas. Cópiala solo si aún no tienes `.env`:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

El archivo `.env` es local y no debe subirse a Git. Para el primer arranque local normalmente puedes dejar la plantilla tal cual. No escribas claves de API en el README, en el código fuente ni en capturas que compartas.

### 4. Verificar e instalar los modelos

Primero asegúrate de que Ollama esté abierto. En una terminal puedes consultar el servicio y los modelos instalados:

```powershell
ollama list
```

Comprueba si están todos los modelos que declara el proyecto:

```powershell
uv run python -m proyecto.config.preparar_modelos
```

Si el resultado indica que faltan modelos, descárgalos:

```powershell
uv run python -m proyecto.config.preparar_modelos --instalar
```

La descarga puede tardar y ocupar varios GB. El programa verifica los modelos definidos en `proyecto/config/models.yaml`, incluido el modelo de OCR de PDF. Para el filtro local de relevancia documental también se necesita `bge-large:latest`; se instala aparte:

```powershell
ollama pull bge-large:latest
```

Si Ollama está en una dirección diferente, configura `OLLAMA_HOST` en `.env` y usa esa misma dirección desde la aplicación.

## Crear la base de datos sintética

El archivo de la base no se incluye en Git: el repositorio lo genera desde el SQL del proyecto. Desde la raíz ejecuta:

```powershell
uv run python proyecto/bd/cargar_bd.py
```

Al terminar debe existir `proyecto/bd/banamex.db`. Puedes verificarlo así:

```powershell
Test-Path proyecto/bd/banamex.db
```

Debe imprimir `True`. El cargador **borra y vuelve a crear** ese archivo. En un clon recién preparado está bien; si ya tienes una base local con cambios que quieras conservar, haz una copia antes de ejecutar el cargador.

La aplicación lee la ruta de `proyecto/config/data_connection.yaml`. Si defines `DATABASE_URL` en `.env`, esa variable tiene prioridad. Cambiar o regenerar la base cambia su hash de autorización; después tendrás que volver a crear las identidades locales.

## Crear usuarios e iniciar sesión

No hay cuentas precargadas, registro web ni selector de rol. El operador crea las identidades desde PowerShell. La contraseña se solicita en la consola y debe tener al menos 16 caracteres; no se imprime ni se guarda en texto plano.

### Usuario normal

El usuario normal queda vinculado a **un solo ID de cliente** y no recibe permisos administrativos. Para la base sintética, por ejemplo:

```powershell
uv run python -m proyecto.security.local_auth --usuario usuario_prueba --rol normal --clientes 1
```

### Usuario auditor para probar gobierno de datos

Data Steward requiere el permiso `governance`. El siguiente ejemplo concede permisos de auditoría/agregados y gobierno, pero limita la sesión a los clientes `1`, `2` y `25`:

```powershell
uv run python -m proyecto.security.local_auth --usuario auditor_prueba --rol auditor --clientes 1,2,25 --permisos audit,aggregate,governance
```

El alcance del ejemplo es solo una muestra: los resultados de esa cuenta se refieren a esos clientes, no al banco completo. Para PII hay permisos adicionales (`pii:nombre`, `pii:rfc`); no los agregues salvo que la prueba requiera expresamente esos campos.

Después de aprovisionar una identidad, entra a la app con el identificador y la clave que escribiste. Si ya existía ese nombre, el programa no lo sobrescribe: elige otro identificador o revisa las identidades locales.

La identidad está ligada a la ruta y al hash de la base actual. Si regeneras la base o cambias su contenido, vuelve a aprovisionar al usuario autorizado.

## Arrancar la aplicación

Desde la raíz del repositorio:

```powershell
uv run streamlit run proyecto/ui/app.py --server.address 127.0.0.1
```

Cuando Streamlit indique que está listo, abre en tu navegador:

```text
http://127.0.0.1:8501
```

Inicia sesión con una identidad que hayas creado. Mantén abierta la terminal mientras uses la app: allí se muestran los mensajes del servidor. Para detenerla, vuelve a la terminal y presiona `Ctrl+C`.

Si el puerto `8501` está ocupado, Streamlit puede seleccionar otro puerto y lo indicará en la consola. Abre exactamente la URL local que muestre.

## Cómo usar el asistente

Escribe una pregunta concreta en el chat. Nombra la tabla o el periodo cuando aplique y especifica qué quieres obtener. Ejemplos:

| Para… | Prueba una pregunta como… |
|---|---|
| Consultar la calidad de datos (cuenta con permiso `governance`) | `¿Qué problemas de calidad tienen raw_clientes?` |
| Elegir explícitamente una tabla | `Revisa valores faltantes y duplicados en raw_saldos.` |
| Consultar analítica propia | `¿Cuáles fueron mis movimientos de junio de 2026?` |
| Consultar normatividad | `¿Qué dice el aviso de privacidad sobre el uso de datos personales?` |
| Preguntar por un archivo | Adjunta un documento admitido y pregunta por un dato específico que aparezca en él. |

Si Data Steward no recibe un nombre de tabla claro, puede pedirte que elijas una. Si la respuesta no encuentra evidencia documental o la consulta rebasa los permisos de tu identidad, debe indicarlo en vez de inventar datos o ampliar el acceso.

El panel **Traza y evidencia** permite revisar qué herramientas se llamaron, su estado, fuentes y tiempos. Una respuesta lenta puede deberse al inicio en frío del modelo local, al OCR de un PDF o a una llamada externa a Pinecone.

## Agentes y modelos

Los nombres efectivos de los modelos viven en `proyecto/config/models.yaml`; para cambiarlos, edita ese archivo y asegúrate de instalar el modelo con Ollama.

| Componente | Para qué sirve | Modelo configurado |
|---|---|---|
| Orquestador | Planea el trabajo, coordina especialistas y sintetiza resultados | `mimo-v2.6` |
| Data Steward | Metadatos, calidad y gobierno de datos; reporta agregados | `qwen2.5:7b-instruct` |
| Data Analyst | Consultas cuantitativas con SQL de solo lectura y alcance por cliente | `mimo-v2.6` |
| Normatividad RAG | Busca fragmentos y fuentes de gobierno/normatividad | `llama3.1:latest` |
| Document Intelligence | Extrae o describe imágenes y convierte documentos para consulta | `qwen2.5vl:7b` |
| OCR de PDF | Lee páginas escaneadas o con poco texto | `qwen2.5vl:3b` |
| Relevancia documental | Comprueba si el archivo adjunto es pertinente para el dominio | `qwen2.5:7b-instruct` |
| Embeddings documentales | Compara adjuntos con referencias locales calibradas | `bge-large:latest` |

### Data Steward

- Inspecciona el catálogo, metadatos y conteos de calidad.
- No muestra registros completos: las herramientas de calidad devuelven conteos agregados.
- Si falta la tabla, pide aclaración en lugar de elegir una por su cuenta.
- Requiere una identidad auditor con los permisos correspondientes.
- Un duplicado o incidencia se reporta para revisión; no se borran filas automáticamente.

### Data Analyst

- Convierte preguntas financieras en operaciones de consulta permitidas.
- Usa SQL de solo lectura, un catálogo de métricas y validación SQL.
- Aplica el alcance de cliente/cuenta de la sesión. El usuario normal no puede pedir datos de otros clientes.
- Las gráficas se generan en el servidor a partir de consultas validadas; el modelo no ejecuta código gráfico arbitrario.

### Normatividad RAG

- Recupera evidencia del corpus de `data_governance_files/`.
- Puede usar el índice Pinecone si está configurado; tiene una ruta local de recuperación como alternativa.
- Si no encuentra respaldo suficiente, la respuesta debe decirlo. Los scores de recuperación se muestran en la traza, no como hechos de la respuesta.

### Document Intelligence

- Acepta imágenes PNG, JPG/JPEG, WEBP, GIF y BMP de hasta 10 MB.
- Acepta PDF, DOCX, XLSX, PPTX, CSV, HTML/HTM, TXT y Markdown de hasta 25 MB.
- MarkItDown convierte formatos Office/texto compatibles; los PDF con capa de texto se extraen directamente y las páginas escaneadas pueden requerir OCR local.
- El OCR de PDF tiene límites de páginas configurables. Un archivo grande o escaneado puede tardar varios minutos.
- El filtro de relevancia de documentos usa embeddings locales y referencias documentales que debe preparar el operador. En un clon nuevo, la admisión puede estar deshabilitada hasta que esas referencias y su calibración estén disponibles. Consulta [preparar el filtro documental](#preparar-el-filtro-documental-opcional).

## Archivos adjuntos

1. Confirma que iniciaste sesión.
2. Adjunta el archivo con el botón `+` de la interfaz.
3. Escribe la pregunta en el mismo envío; por ejemplo: `¿Qué vigencia aparece en mi identificación?`.
4. Revisa la traza para ver extracción, filtro y evidencia.

La carga no garantiza que el documento sea admitido. Si la traza indica `indeterminado`, `rechazado` o un error técnico, la aplicación detiene la consulta al documento. Eso no necesariamente significa que el archivo no se haya recibido; revisa el evento y la configuración indicada.

### Preparar el filtro documental (opcional)

Para que el sistema pueda comparar adjuntos con referencias, Ollama debe tener `bge-large:latest` y el operador debe preparar referencias aprobadas y ejemplos sintéticos de calibración. La calibración debe separar ejemplos positivos de negativos; si no hay separación suficiente, el sistema falla de forma cerrada y no admite el filtro.

El registro se guarda fuera del repositorio, en el almacenamiento privado local de referencias. No coloques documentos privados, originales de clientes ni vectores de adjuntos en Git, OneDrive o Pinecone. El mecanismo compara similitud de tipo; **no certifica autenticidad, titularidad, vigencia ni aprobación bancaria**.

Consulta la ayuda de preparación:

```powershell
uv run python -m proyecto.agents.document_similarity --help
```

La herramienta recibe `--referencias` (PDF de referencia autorizados) y `--calibracion` (JSON de ejemplos sintéticos). Usa referencias y calibración aprobadas por el equipo; no uses documentos reales de clientes.

## Configuración

### Archivos principales

| Archivo | Qué controla |
|---|---|
| `.env` | Variables locales y claves opcionales. No se sube a Git. |
| `.env.example` | Plantilla de variables sin secretos. |
| `proyecto/config/models.yaml` | Modelo y proveedor de cada agente y el OCR de PDF. |
| `proyecto/config/data_connection.yaml` | Ruta SQLite por defecto. |
| `proyecto/config/memory.yaml` | Configuración de memoria de largo plazo; desactivada por defecto. |
| `proyecto/config/calidad_datos.yaml` | Reglas y claves declaradas de calidad (si está presente en esta versión). |

### Variables de entorno usadas con frecuencia

| Variable | Para qué sirve |
|---|---|
| `OLLAMA_HOST` | Dirección del servicio Ollama; por defecto `http://localhost:11434`. |
| `DATABASE_URL` | Sobrescribe la ruta SQLite declarada en `data_connection.yaml`. Déjala vacía para la configuración normal. |
| `PINECONE_API_KEY`, `INDEX_NAME` | Credenciales y nombre del índice normativo; opcionales si usarás el corpus local. |
| `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | Trazado y evaluación opcionales en LangSmith. |
| `LANGSMITH_TRACING` | Controla el trazado general. Si no vas a usar LangSmith, déjalo desactivado. |
| `PROYECTO_AUTH_MODE` | El valor normal es `local`; `demo` no elimina el requisito de autenticación. |
| `PROYECTO_AUTH_DIR` | Ubicación privada de identidades; si se deja vacía, el sistema usa la carpeta local del usuario. |
| `DOCUMENT_INTELLIGENCE_MODEL` | Sobrescribe el modelo de visión de imágenes. |
| `DOCUMENT_PDF_MODEL` | Sobrescribe el modelo OCR de PDF. |
| `MCP_TIMEOUT` | Límite de espera MCP general; el valor predeterminado es 180 segundos. |
| `MCP_DOCUMENT_TIMEOUT` | Límite de espera de herramientas documentales; el valor predeterminado es 1800 segundos. |

No es necesario rellenar todas las variables para una ejecución básica local. Para saber qué variables reconoce esta versión, revisa `.env.example` y el módulo que las consume.

## Seguridad y privacidad

- Los datos de ejemplo son sintéticos. La base se genera localmente y no está versionada.
- La autenticación local crea usuarios por operador; el chat no puede cambiar el rol ni el alcance.
- Las identidades locales se guardan fuera del repositorio, normalmente bajo `%LOCALAPPDATA%\ProyectoFinalFinal\auth` en Windows.
- Data Analyst aplica SQL de solo lectura y alcance por cliente/cuenta.
- Data Steward requiere permisos de gobierno y devuelve conteos, no filas personales.
- Los archivos cargados se vinculan a la identidad/sesión y se verifican antes de leerse. Cerrar sesión o limpiar la conversación elimina el acceso al contexto del archivo.
- El historial de conversación y el contexto de documentos no son memoria persistente compartida entre sesiones.
- Pinecone y LangSmith son servicios externos opcionales. Configúralos conscientemente; no envíes información real o sensible.

La autenticación local es para desarrollo en un equipo controlado, no reemplaza un proveedor de identidad, gestión corporativa de secretos o controles de producción.

## Pruebas y evaluaciones

### Pruebas automatizadas deterministas

Instala las dependencias de desarrollo con `uv sync --all-groups`. Ejecuta las pruebas del repositorio:

```powershell
uv run pytest -q
```

La configuración de pytest dirige ese comando a `tests/`. También puedes incluir las pruebas del evaluador de agentes:

```powershell
uv run pytest tests evaluacion_agentes/pruebas -q
```

Pruebas focalizadas de Data Steward:

```powershell
uv run pytest tests/historias/test_us02_data_steward.py tests/regresion/test_data_steward_alcance.py evaluacion_agentes/pruebas/test_reglas.py -q
```

### Evaluación de agentes

El evaluador separado calcula respuestas esperadas desde SQL independiente y guarda reportes JSON/HTML localmente:

```powershell
uv run python -m evaluacion_agentes.correr --agente data_steward --etiqueta prueba
```

Para ver agentes, casos y opciones disponibles:

```powershell
uv run python -m evaluacion_agentes.correr --help
```

Para subir una evaluación a LangSmith se requiere configurarlo y pasar la opción `--langsmith`; sin esa opción, los resultados se guardan localmente.

### DeepEval

DeepEval ejecuta casos de historias de usuario contra el sistema y puede usar un modelo juez. Requiere Ollama, la base sintética y los servicios que use cada caso. Puede ser lento y generar consumo de recursos.

```powershell
uv run deepeval test run deepeval/test_agente.py
```

Para omitir las métricas que requieren un juez LLM (el agente bajo prueba todavía se ejecuta):

```powershell
$env:DEEPEVAL_SOLO_REGLAS = '1'
uv run deepeval test run deepeval/test_agente.py
Remove-Item Env:DEEPEVAL_SOLO_REGLAS
```

Para listar casos sin ejecutarlos:

```powershell
uv run pytest deepeval --collect-only -q
```

No ejecutes las pruebas en paralelo: las mediciones dejan de ser comparables y varios casos comparten servicios locales.

## Estructura del repositorio

```text
ProyectoFinalFinal/
├── proyecto/
│   ├── agents/              # Especialistas y lógica de documentos
│   ├── orchestration/       # Planner, capacidades y grafo LangGraph
│   ├── mcp_servers/         # Servidores MCP de los agentes
│   ├── security/            # Login local, permisos y acceso a archivos
│   ├── ui/                  # Interfaz Streamlit
│   ├── config/              # Modelos, base, memoria y calidad
│   ├── bd/                  # Esquema SQL y generador de SQLite sintética
│   └── servicio.py          # Puerta entre UI, adjuntos y orquestador
├── data_governance_files/   # Corpus local de normatividad/gobierno
├── tests/                   # Pruebas unitarias, integración y regresión
├── evaluacion_agentes/      # Evaluador determinista con reportes locales/LangSmith
├── deepeval/                # Casos de extremo a extremo por historia de usuario
├── docs/                    # Reportes y guiones de demostración
├── pyproject.toml           # Paquetes y configuración de pytest
├── uv.lock                  # Versiones reproducibles de dependencias
└── .env.example             # Plantilla de configuración local
```

## Solución de problemas

### `uv` no se reconoce

Instala `uv`, cierra y vuelve a abrir PowerShell, y ejecuta `uv --version`. Asegúrate de estar en la carpeta del repositorio antes de correr `uv sync`.

### Ollama no responde

Abre la aplicación Ollama. Si no está ejecutándose, inicia `ollama serve` en otra terminal y deja esa terminal abierta. Revisa `OLLAMA_HOST` y confirma:

```powershell
ollama list
uv run python -m proyecto.config.preparar_modelos
```

### Falta un modelo

Ejecuta `uv run python -m proyecto.config.preparar_modelos --instalar`. Para el filtro de relevancia documental ejecuta además `ollama pull bge-large:latest`.

### No puedo iniciar sesión

Las cuentas no vienen creadas. Crea un usuario con `proyecto.security.local_auth` y usa exactamente su identificador. La clave debe tener 16 caracteres o más. Si regeneraste la base o cambiaste su ruta, crea de nuevo la identidad autorizada.

### Data Steward dice acceso denegado

Inicia sesión con una identidad auditor que tenga el permiso `governance`. La cuenta normal no recibe permisos de gobierno de datos. El permiso auditor no significa acceso automático a todos los clientes: los resultados se limitan al conjunto asignado.

### La base de datos no existe

Desde la raíz ejecuta `uv run python proyecto/bd/cargar_bd.py` y confirma que `proyecto/bd/banamex.db` exista. Comprueba también que `DATABASE_URL`, si está definida, no apunte a otra ubicación.

### No hay resultados normativos

Si Pinecone no está configurado, el agente usa la recuperación local cuando está disponible. Comprueba que `data_governance_files/` contenga el corpus y pregunta por un concepto que aparezca en esos documentos. Si no existe evidencia suficiente, el agente debe indicarlo.

### El adjunto queda indeterminado o no se procesa

Revisa la traza: recepción, validación, filtro de relevancia y preparación de evidencia son pasos diferentes. Verifica formatos y tamaño, que Ollama esté activo, que `bge-large:latest` esté instalado y que el operador haya preparado el almacén privado de referencias con calibración. No significa automáticamente que el archivo no se haya subido.

### Las respuestas son lentas

Los modelos locales pueden tardar más en su primer uso porque Ollama debe cargarlos en memoria. Un equipo con poca RAM puede descargarlos y volverlos a cargar entre turnos. El OCR de PDF escaneado es especialmente lento. Evita ejecutar varias evaluaciones o conversaciones en paralelo.

### Windows bloquea `python.exe`

Si Windows muestra un bloqueo de Code Integrity/App Control, no desactives la política de seguridad. En un equipo administrado, solicita al área de TI que revise el evento y autorice un intérprete aprobado. El error ocurre antes de que el proyecto pueda iniciar.

## Límites conocidos

- Es un prototipo académico sobre datos sintéticos; no está certificado ni listo para producción bancaria.
- Los modelos pueden equivocarse o pedir reformular preguntas. Verifica cifras y fuentes antes de usarlas en una presentación o decisión.
- El Data Analyst responde dentro de las tablas, métricas, periodos y permisos implementados; no es SQL arbitrario.
- La recuperación RAG depende del corpus disponible. Una cita solo es útil si apunta a una fuente presente y pertinente.
- OCR y extracción dependen de la calidad del archivo y del modelo local. Leer un documento no verifica su autenticidad ni titularidad.
- La admisión documental depende de referencias y calibración locales; si no están configuradas, el filtro puede detener el procesamiento.
- Las reglas de calidad detectan y reportan incidencias; no corrigen automáticamente la base.
- Las pruebas automatizadas no equivalen a certificación legal, de seguridad o de calidad bancaria.

---

Para contribuir, trabaja en una rama, mantén los datos sintéticos, agrega pruebas junto con cambios funcionales y nunca subas `.env`, bases locales, credenciales ni documentos privados.
