[English](README.md) | Español

# leyes-pe

Chat y buscador de legislación peruana. Responde con la cita del artículo exacto, comprueba cada
cita contra la base de datos antes de enseñarla y avisa si un artículo está modificado o derogado.

Python 3.14 · PostgreSQL 17 + pgvector · BGE-M3 · FastAPI · React · MCP

![leyes-pe responde cuántos días de vacaciones corresponden al año y abre el artículo 10 del Decreto Legislativo 713, marcado como verificado y modificado](docs/demo.gif)

*Grabación real con un modelo local (qwen3.5:9b en Ollama).*

## Qué resuelve

Un chat generalista inventa artículos y no sabe si una norma sigue vigente. Aquí:

- **La cita existe.** El modelo solo puede citar artículos recuperados; después, otro modelo juzga si
  cada uno respalda la frase. Lo que no se comprueba no se enseña, y si no queda nada, se abstiene.
- **La vigencia es un dato.** Sale de las notas del editor oficial, que se guardan literales con su
  posición en el documento. Pedir un artículo derogado devuelve un aviso, no otro parecido.
- **Lo anulado se nota.** Las sentencias del Tribunal Constitucional que anulan o interpretan artículos de
  la base están registradas (28 sentencias, 81 artículos), con su expediente y enlace. El servidor MCP
  avisa antes del texto; en el chat web se ven solo en las notas del artículo.
- **La norma tiene identidad propia.** Se guarda `DECRETO LEGISLATIVO 295, art. 1969`, no la página de
  un PDF.

## Lo que está medido

50 consultas anotadas a mano leyendo la base, sin usar el buscador (`eval/golden.toml`). La cifra es
cuántas tienen un artículo correcto entre los 10 primeros:

| Tipo de consulta | Solo palabras (BM25) | Híbrida: BM25 + BGE-M3 |
|---|---|---|
| Cita exacta: «artículo 1969 del Código Civil» | 12 de 12 | 12 de 12 |
| Término técnico: «prescripción adquisitiva» | 11 de 16 | 16 de 16 |
| Lenguaje corriente: «¿me pueden despedir por faltar tres días?» | 0 de 22 | 13 de 22 |

El lenguaje corriente es lo que peor va. El chat lo mejora reescribiendo la pregunta con un LLM.

La base con la que se midió tenía 28.757 artículos de 297 normas: 3.685 modificados y 509 derogados.

## Cómo funciona

```
PDF de El Peruano ─► articulado ─► Postgres ─► índice de texto + vectores
                                                        │
pregunta ─► clasificar ─► buscar (híbrida) ─► redactar ─► verificar cada cita ─► respuesta
```

```
src/leyes_pe/
├── catalog/        el catálogo de normas del SPIJ
├── ingestion/      descarga, texto del PDF y separación en artículos
├── validity/       qué norma modificó o derogó a cuál
├── indexing/       texto completo y reconocimiento de normas citadas
├── retrieval/      embeddings y búsqueda híbrida
├── engine/         de la pregunta a la respuesta verificada
├── llm/            el único sitio que conoce al proveedor
├── api/            FastAPI: chat por SSE, sesiones, acceso con Google y saldo
├── diagnostics.py  comprobaciones de la base (`leyes doctor`)
└── mcp_server.py   las búsquedas como herramientas para otro asistente
web/                la interfaz, en React
eval/               los juegos de consultas y los programas que miden
```

## Ponerlo en marcha

Necesitas Python 3.14, Node y Docker.

```powershell
docker run -d --name leyes-pe-db -p 5433:5432 -e POSTGRES_USER=leyes -e POSTGRES_PASSWORD=leyes -e POSTGRES_DB=leyes_pe pgvector/pgvector:pg17
docker exec leyes-pe-db createdb -U leyes leyes_pe_test

python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env        # la clave del LLM y, para el chat web, las de Google
alembic upgrade head

cd web; npm ci; npm run build; cd ..
```

Sin cuenta de OpenAI también funciona con un modelo local de Ollama: define `OPENAI_BASE_URL` como
variable de entorno (`http://127.0.0.1:11434/v1`), pon cualquier texto en `OPENAI_API_KEY` y el nombre
del modelo en `LLM_MODEL` y `LLM_FAST_MODEL`. Pon `none` en `LLM_WRITER_EFFORT` y
`LLM_JUDGE_EFFORT`, y dale al modelo un contexto de 16.000 tokens. Está probado con qwen3.5:9b en unas
pocas consultas, no medido.

Los textos legales no están en el repositorio. Se cargan con `leyes catalogo`, `leyes ingerir`,
`leyes indexar`, `leyes embeber`, `leyes hechos` y `leyes vigencia`, en el orden y con las
comprobaciones de [docs/UPDATING-THE-CORPUS.md](docs/UPDATING-THE-CORPUS.md). La descarga espera 2
segundos entre documentos y los guarda en disco; antes de usarla, revisa las condiciones de El Peruano.

| Para | Orden |
|---|---|
| Buscar desde la terminal | `leyes buscar "despido arbitrario" --hibrido` |
| Abrir el chat | `start-server.bat`, y guía de [acceso con Google](docs/GOOGLE-LOGIN.md) |
| Usarlo desde otro asistente | [servidor MCP](docs/MCP-SERVER.md), sin LLM ni clave |
| Pruebas | `pytest` (con la base de datos encendida) |
| Medir la búsqueda | `python eval/measure.py` |

## Límites

- No sustituye a la fuente oficial ni a un abogado.
- Tiene el texto de unas 300 normas, no de toda la legislación. Cuando algo falta, lo dice.
- La actualización es manual: una norma publicada hoy no aparece hasta la siguiente carga.
- No recoge las sentencias del Poder Judicial que anulan decretos (acción popular).
- En una conversación, el modelo completa las repreguntas («¿y si son cuatro días?») con el tema anterior
  y a veces se equivoca de tema. El chat enseña lo que entendió y deja buscar la pregunta tal como se
  escribió.
- Si el proveedor del LLM falla, el chat dice que no pudo comprobar las citas, no que falló el proveedor.

## Uso de IA en el desarrollo

Desarrollé este proyecto con ayuda de Claude Code. La mayor parte del código se escribió así, a partir
de especificaciones, mediciones y pruebas.

## Licencia

[MIT](LICENSE). Lo que viene de terceros está en [THIRD-PARTY.md](THIRD-PARTY.md). Ojo con PyMuPDF, que
lee los PDF: es AGPL-3.0 y sus condiciones se aplican a quien ofrezca el programa completo.
