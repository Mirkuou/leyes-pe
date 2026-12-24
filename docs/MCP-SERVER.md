# The MCP server: using the corpus from an assistant on this machine

`python -m leyes_pe.mcp_server` lets an assistant (Proyecto Y, Claude Code) search and read
articles. It uses no LLM and no key: it returns the articles with their reference, their status
(in force, amended or repealed) and their source, and the assistant writes the answer. It is read-only.

| Tool | What it does |
|---|---|
| `search_articles(query, limit=10)` | The most similar articles. Warns if what is cited is repealed or is not in the database. |
| `read_article(law, article)` | A whole article, even if it is repealed. |

## Before using it

1. The database must be running: `docker start leyes-pe-db`.
2. Ollama must be open, with `bge-m3`. It also works without it, but then it loads the model in its
   own process: 3.6 GB of memory and about 10 seconds on the first search.

## Connecting it to Proyecto Y

In `%LOCALAPPDATA%\proyecto_y\proveedores.toml`:

```toml
[[mcp]]
id      = "leyes"
command = 'C:\ruta\a\leyes-pe\.venv\Scripts\python.exe'
args    = ["-m", "leyes_pe.mcp_server"]
cwd     = 'C:\ruta\a\leyes-pe'
sale    = false
timeout_llamada = 120.0
```

It asks for permission the first time, and again if the tools or their descriptions change.

## Connecting it to Claude Code

```
claude mcp add --scope user leyes -- C:\ruta\a\leyes-pe\.venv\Scripts\python.exe -m leyes_pe.mcp_server
```

## What it does not do

Nothing checks the citations here, unlike in the web chat: **you have to read the article being
cited**. With `qwen3.5:2b` (2026-12-17) the assistant found the right article and explained it
backwards; with `qwen3.5:9b` it read it correctly, and still added a citation that was not in the text.
