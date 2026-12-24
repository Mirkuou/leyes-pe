English | [Español](README.es.md)

# leyes-pe

Chat and search engine for Peruvian legislation. It answers with a citation to the exact article, checks
every citation against the database before showing it, and warns when an article has been amended or
repealed.

Python 3.14 · PostgreSQL 17 + pgvector · BGE-M3 · FastAPI · React · MCP

The interface, the model prompts and the data are in Spanish, because the project is about Peruvian law.

![leyes-pe answers how many days of holiday a year an employee gets and opens article 10 of Decreto Legislativo 713, flagged as verified and amended](docs/demo.gif)

*Real recording with a local model (qwen3.5:9b on Ollama).*

## What it solves

A general-purpose chat makes articles up and does not know whether a law is still in force. Here:

- **The citation exists.** The model can only cite articles that were retrieved; then another model judges
  whether each one supports the sentence. Whatever cannot be checked is not shown, and if nothing is left,
  it declines to answer.
- **Being in force is a piece of data.** It comes from the official publisher's notes, which are stored
  verbatim with their position in the document. Asking for a repealed article returns a warning, not a
  similar article.
- **Struck-down articles are flagged.** Rulings of the Tribunal Constitucional (constitutional court) that
  strike down or interpret articles in the database are recorded (28 rulings, 81 articles), with their case
  number and link. The MCP server warns before the text; the web chat only shows them in the article's notes.
- **Each law has its own identity.** What gets stored is `DECRETO LEGISLATIVO 295, art. 1969`, not a page
  of a PDF.

## What has been measured

50 queries annotated by hand by reading the database, without using the search engine
(`eval/golden.toml`). The figure is how many have a correct article in the top 10:

| Type of query | Words only (BM25) | Hybrid: BM25 + BGE-M3 |
|---|---|---|
| Exact citation: «artículo 1969 del Código Civil» | 12 of 12 | 12 of 12 |
| Technical term: «prescripción adquisitiva» (acquisitive prescription) | 11 of 16 | 16 of 16 |
| Everyday language: «¿me pueden despedir por faltar tres días?» (can I be fired for missing three days?) | 0 of 22 | 13 of 22 |

Everyday language is the weakest case. The chat improves it by rewriting the question with an LLM.

The database used for the measurement had 28,757 articles from 297 laws: 3,685 amended and 509 repealed.

## How it works

```
El Peruano PDF ─► split into articles ─► Postgres ─► full-text index + vectors
                                                              │
question ─► classify ─► search (hybrid) ─► write ─► verify each citation ─► answer
```

El Peruano is Peru's official gazette.

```
src/leyes_pe/
├── catalog/        the catalogue of laws from SPIJ, the Ministry of Justice's legal database
├── ingestion/      download, PDF text and splitting into articles
├── validity/       which law amended or repealed which
├── indexing/       full-text search and recognition of cited laws
├── retrieval/      embeddings and hybrid search
├── engine/         from the question to the verified answer
├── llm/            the only place that knows the provider
├── api/            FastAPI: chat over SSE, sessions, Google sign-in and balance
├── diagnostics.py  database checks (`leyes doctor`)
└── mcp_server.py   the searches as tools for another assistant
web/                the interface, in React
eval/               the query sets and the programs that measure
```

## Getting started

You need Python 3.14, Node and Docker.

```powershell
docker run -d --name leyes-pe-db -p 5433:5432 -e POSTGRES_USER=leyes -e POSTGRES_PASSWORD=leyes -e POSTGRES_DB=leyes_pe pgvector/pgvector:pg17
docker exec leyes-pe-db createdb -U leyes leyes_pe_test

python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env        # the LLM key and, for the web chat, the Google ones
alembic upgrade head

cd web; npm ci; npm run build; cd ..
```

It also works without an OpenAI account, using a local Ollama model: set `OPENAI_BASE_URL` as an
environment variable (`http://127.0.0.1:11434/v1`), put any text in `OPENAI_API_KEY` and the model name in
`LLM_MODEL` and `LLM_FAST_MODEL`. Set `LLM_WRITER_EFFORT` and `LLM_JUDGE_EFFORT` to `none`, and
give the model a 16,000-token context. This has been tried with qwen3.5:9b on a few queries, not measured.

The legal texts are not in the repository. They are loaded with `leyes catalogo`, `leyes ingerir`,
`leyes indexar`, `leyes embeber`, `leyes hechos` and `leyes vigencia`, in the order and with the checks
described in [docs/UPDATING-THE-CORPUS.md](docs/UPDATING-THE-CORPUS.md). The download waits 2 seconds
between documents and saves them to disk; before using it, read El Peruano's terms.

| To | Run |
|---|---|
| Search from the terminal | `leyes buscar "despido arbitrario" --hibrido` |
| Open the chat | `start-server.bat`, and the [Google sign-in](docs/GOOGLE-LOGIN.md) guide |
| Use it from another assistant | [MCP server](docs/MCP-SERVER.md), no LLM or key needed |
| Run the tests | `pytest` (with the database running) |
| Measure the search | `python eval/measure.py` |

## Limitations

- It does not replace the official source or a lawyer.
- It has the text of about 300 laws, not of all the legislation. When something is missing, it says so.
- Updating is manual: a law published today does not show up until the next load.
- It does not include the Poder Judicial (ordinary courts) rulings that strike down decrees (acción popular).
- In a conversation, the model completes follow-up questions («¿y si son cuatro días?», "and if it is four
  days?") with the previous topic, and sometimes gets the topic wrong. The chat shows what it understood and
  lets you search the question exactly as you wrote it.
- If the LLM provider fails, the chat says it could not check the citations, not that the provider failed.

## Use of AI in development

I built this project with the help of Claude Code. Most of the code was written that way, from
specifications, measurements and tests.

## License

[MIT](LICENSE). Third-party material is listed in [THIRD-PARTY.md](THIRD-PARTY.md). Watch out for PyMuPDF,
which reads the PDFs: it is AGPL-3.0, and its terms apply to anyone offering the complete program.
