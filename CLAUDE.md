# Knowledge Assistant

A small RAG (retrieval-augmented generation) app that answers questions over a fixed set of GitLab handbook pages. The docs are chunked and stored in a local Chroma vector database. A FastAPI `POST /ask` endpoint retrieves the most relevant chunks and asks Claude to answer using only those chunks, citing them as `[N]`.

## Structure

```
app/
  chunking.py    Pure functions: split markdown by heading, then into overlapping size-bounded chunks
  db.py          SQLite store (data/app.db): documents (from manifest.csv), users, role -> classification mapping, audit_log
  ingest.py      `python -m app.ingest`: data/docs/*.md|*.txt -> chunks -> Chroma (upsert)
  retrieval.py   retrieve(question, allowed_classifications, top_k): filtered Chroma query, plain dicts
  search.py      `python -m app.search "question" --user ID`: CLI for inspecting retrieval alone
  main.py        FastAPI app; POST /ask = auth (X-User-Id) -> retrieve top 5 -> prompt Claude -> answer + sources
data/docs/       Source handbook pages (markdown) + manifest.csv (title, URL, topic, classification)
data/chroma/     Persistent Chroma store (gitignored; rebuilt by ingestion)
data/app.db      SQLite document metadata (gitignored; rebuilt by ingestion)
prompts/         System prompts, versioned by filename (answer_v1.txt)
tests/           pytest suite + test_questions.txt (manual questions with expected behavior)
hello_claude.py  Standalone first Claude API call; not part of the app
```

How the pieces connect:
- Ingestion: `db.load_manifest` replaces the `documents` table from `manifest.csv` -> `load_documents` -> `chunk_document` (heading split, then 1000-char chunks with 150-char overlap) -> `collection.upsert` with ids `"{filename}::{chunk_index}"` and metadata `source`, `heading`, `chunk_index`, plus the document's `title`, `source_url`, `topic` and `classification`. Embeddings come from Chroma's default embedding function, at both ingest and query time.
- Answering: `get_current_user` looks up `X-User-Id` in the `users` table (401 if missing or unknown) -> `db.allowed_classifications(role)` -> `retrieve` -> `format_documents` wraps chunks in numbered `<document index="N">` blocks -> `client.messages.create` with the system prompt from `prompts/` -> `AskResponse` (answer, sources with `source_url` and `classification`, user_id, role, model, prompt_version, token counts).
- Auditing: every `/ask` request writes exactly one `audit_log` row from a `finally` block in `ask()`. That includes 401s, upstream errors, unexpected 500s, and 422s (through the `RequestValidationError` handler). Anthropic API errors become a 502 with a short reason, e.g. "Upstream model error: authentication failed".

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

# Build or refresh the metadata DB and vector store (required before search or /ask)
python -m app.ingest

# Check retrieval without calling Claude
python -m app.search "What BI tool do we use?" --user analyst_user   # default: guest_user

# Run the API server
uvicorn app.main:app --reload
curl -X POST localhost:8000/ask -H 'Content-Type: application/json' \
  -H 'X-User-Id: analyst_user' -d '{"question": "What BI tool do we use?"}'

# Tests (no API key or Chroma store needed)
python -m pytest -q
```

Ingestion upserts and never deletes. After removing or shortening a doc in `data/docs/`, delete `data/chroma/` and re-run `python -m app.ingest` so stale chunks don't linger.

## Conventions

- **Keep the layers separate.** `chunking.py` is pure (no I/O, no Chroma). `retrieval.py` only talks to Chroma and returns plain dicts. Prompt formatting and Anthropic calls live only in `main.py`. Put new logic in the layer it belongs to.
- **Shared constants have one home.** `CHROMA_DIR`, `COLLECTION_NAME`, `CHUNK_SIZE` and `OVERLAP` are defined in `app/ingest.py`, and paths are built from `BASE_DIR` with `pathlib`. Import them rather than redefining them.
- **Prompts are files, versioned by name.** Don't edit a prompt in place once it's in use. Add `prompts/answer_v2.txt` and bump `PROMPT_VERSION` in `main.py`, so `/ask` responses record which prompt produced them. `tests/test_main.py` checks that the prompt contains the exact fallback string "I don’t know based on the available documents." (with a curly apostrophe).
- **Citation indices must line up.** The `[N]` Claude cites, the `<document index="N">` blocks and `SourceInfo.index` are all 1-based in retrieval order. Keep them in sync if you change formatting.
- **Tests mock external services.** Endpoint tests patch `app.main.retrieve` and `app.main.client.messages.create`; they must not hit Chroma or the Claude API. They use a temporary SQLite DB via `monkeypatch.setattr(db, "DB_PATH", ...)`. The one exception is `tests/test_retrieval_integration.py`, which builds a real temporary Chroma collection to prove the access filter runs inside the query; keep it unmocked. Test names describe behavior (`test_ask_returns_502_when_response_has_no_text_block`). Add a test with any behavior change in `chunking.py` or `main.py`.
- **Style:** type hints on function signatures, modern syntax (`list[dict]`, `str | None`), and docstrings that explain behavior and edge cases. Modules with a CLI document their usage (`python -m app.<module>`) in the module docstring.
- **Models:** the default model is set via `CLAUDE_MODEL` in `main.py`. Use current Claude model IDs (for example `claude-haiku-5-5`, `claude-sonnet-5-5`).
- **Classification fails closed.** Valid values are exactly `public`, `internal` and `restricted` (`db.VALID_CLASSIFICATIONS`); anything else raises `ValueError` and nothing is written. A doc file missing from the manifest is ingested as `restricted` with a printed warning. Add every new doc to `manifest.csv`.
- **Access control.** `db.ROLE_CLASSIFICATIONS` is the only place roles map to classifications (guest: public; analyst: public, internal; data_steward: all three). Roles come from the `users` table, never from the request. Filtering happens in the Chroma `where` clause inside `retrieve()`; never fetch unfiltered and drop chunks afterwards. `retrieve()` has no default for `allowed_classifications`, so every caller must decide access explicitly. Demo users (`guest_user`, `analyst_user`, `steward_user`) are seeded by `db.connect()`.
- **Audit log rules.** Exactly one row per `/ask` request. Never store the API key, request headers or answer text. `db.write_audit` rejects unknown fields, and `record_audit` redacts key-like strings from `error_message`. A failed audit write is logged with `logger.exception` and must never fail the request. Inspect the log with `sqlite3 -header data/app.db "SELECT * FROM audit_log ORDER BY id DESC LIMIT 20;"`.
- **Never commit** `.env`, `.venv/`, `data/chroma/` or `data/app.db`.

## Known gaps

- `X-User-Id` is an identity claim with no authentication behind it: anyone who knows a user_id can act as that user. It's fine for a demo, but real use needs actual auth (e.g. a signed token).
- A user whose stored role isn't in `ROLE_CLASSIFICATIONS` gets a 500 from `/ask`, not a 403. No data is retrieved either way.
- There's no relevance cutoff: `/ask` always sends the top 5 chunks, and refusing off-topic questions depends entirely on the prompt.
- `/ask` returns a 500 if the Chroma collection doesn't exist yet. Run ingestion first.
- `tests/test_questions.txt` is a list of questions to check by hand, not an automated test.
