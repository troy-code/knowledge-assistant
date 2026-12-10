# Knowledge Assistant

A small RAG (retrieval-augmented generation) app that answers questions over a fixed set of GitLab handbook pages. The docs are chunked and stored in a local Chroma vector database. A FastAPI `POST /ask` endpoint retrieves the most relevant chunks and asks Claude to answer using only those chunks, citing them as `[N]`.

## Structure

```
app/
  chunking.py    Pure functions: split markdown by heading, then into overlapping size-bounded chunks
  ingest.py      `python -m app.ingest`: data/docs/*.md|*.txt -> chunks -> Chroma (upsert)
  retrieval.py   retrieve(question, top_k): query Chroma, return plain dicts
  search.py      `python -m app.search "question"`: CLI for inspecting retrieval alone
  main.py        FastAPI app; POST /ask = retrieve top 5 -> prompt Claude -> answer + sources
data/docs/       Source handbook pages (markdown) + manifest.csv (title, URL, topic, classification)
data/chroma/     Persistent Chroma store (gitignored; rebuilt by ingestion)
prompts/         System prompts, versioned by filename (answer_v1.txt)
tests/           pytest suite + test_questions.txt (manual questions with expected behavior)
hello_claude.py  Standalone first Claude API call; not part of the app
```

How the pieces connect:
- Ingestion: `load_documents` -> `chunk_document` (heading split, then 1000-char chunks with 150-char overlap) -> `collection.upsert` with ids `"{filename}::{chunk_index}"` and metadata `source`, `heading`, `chunk_index`. Embeddings come from Chroma's default embedding function, at both ingest and query time.
- Answering: `retrieve` -> `format_documents` wraps chunks in numbered `<document index="N">` blocks -> `client.messages.create` with the system prompt from `prompts/` -> `AskResponse` (answer, sources, model, prompt_version, token counts).

## Running it

Python 3.12, virtualenv in `.venv/`.

```bash
# Setup (once)
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# .env in the project root (gitignored, never commit it)
ANTHROPIC_API_KEY=...
CLAUDE_MODEL=claude-haiku-5-5   # optional; this is the default

# Build or refresh the vector store (required before search or /ask)
python -m app.ingest

# Check retrieval without calling Claude
python -m app.search "What BI tool do we use?"

# Run the API server
uvicorn app.main:app --reload
curl -X POST localhost:8000/ask -H 'Content-Type: application/json' \
  -d '{"question": "What BI tool do we use?"}'

# Tests (no API key or Chroma store needed)
python -m pytest -q
```

Ingestion upserts and never deletes. After removing or shortening a doc in `data/docs/`, delete `data/chroma/` and re-run `python -m app.ingest` so stale chunks don't linger.

## Conventions

- **Keep the layers separate.** `chunking.py` is pure (no I/O, no Chroma). `retrieval.py` only talks to Chroma and returns plain dicts. Prompt formatting and Anthropic calls live only in `main.py`. Put new logic in the layer it belongs to.
- **Shared constants have one home.** `CHROMA_DIR`, `COLLECTION_NAME`, `CHUNK_SIZE` and `OVERLAP` are defined in `app/ingest.py`, and paths are built from `BASE_DIR` with `pathlib`. Import them rather than redefining them.
- **Prompts are files, versioned by name.** Don't edit a prompt in place once it's in use. Add `prompts/answer_v2.txt` and bump `PROMPT_VERSION` in `main.py`, so `/ask` responses record which prompt produced them. `tests/test_main.py` checks that the prompt contains the exact fallback string "I don’t know based on the available documents." (with a curly apostrophe).
- **Citation indices must line up.** The `[N]` Claude cites, the `<document index="N">` blocks and `SourceInfo.index` are all 1-based in retrieval order. Keep them in sync if you change formatting.
- **Tests mock external services.** Endpoint tests patch `app.main.retrieve` and `app.main.client.messages.create`; they must not hit Chroma or the Claude API. Test names describe behavior (`test_ask_returns_502_when_response_has_no_text_block`). Add a test with any behavior change in `chunking.py` or `main.py`.
- **Style:** type hints on function signatures, modern syntax (`list[dict]`, `str | None`), and docstrings that explain behavior and edge cases. Modules with a CLI document their usage (`python -m app.<module>`) in the module docstring.
- **Models:** the default model is set via `CLAUDE_MODEL` in `main.py`. Use current Claude model IDs (for example `claude-haiku-5-5`, `claude-sonnet-5-5`).
- **Never commit** `.env`, `.venv/` or `data/chroma/`.

## Known gaps

- `data/docs/manifest.csv` isn't read by any code yet. Titles, URLs and classification (including "restricted") are not stored in the chunk metadata or used for filtering.
- There's no relevance cutoff: `/ask` always sends the top 5 chunks, and refusing off-topic questions depends entirely on the prompt.
- `/ask` returns a 500 if the Chroma collection doesn't exist yet. Run ingestion first.
- `tests/test_questions.txt` is a list of questions to check by hand, not an automated test.
