# Knowledge Assistant

A small RAG (retrieval-augmented generation) app that answers questions over a fixed set of GitLab handbook pages. The docs are chunked and stored in a local Chroma vector database. A FastAPI `POST /ask` endpoint retrieves the most relevant chunks and asks Claude to answer using only those chunks, citing them as `[N]`. An MCP server exposes the same governed search to MCP clients such as Claude Code, and a Slack bot answers @mentions and direct messages.

## Structure

```
app/
  chunking.py    Pure functions: split markdown by heading, then into overlapping size-bounded chunks
  db.py          SQLite store (data/app.db): documents (from manifest.csv), users, slack_users, role/audience ->
                 classification rules, audit_log
  ingest.py      `python -m app.ingest`: data/docs/*.md|*.txt -> chunks -> Chroma (upsert)
  retrieval.py   retrieve(question, allowed_classifications, top_k): filtered Chroma query, plain dicts
  search.py      `python -m app.search "question" --user ID`: CLI for inspecting retrieval alone
  service.py     The one governed code path for every front end: user/role lookup, filtered retrieval,
                 Claude call, one audit row per call (ask, search, list_documents)
  main.py        HTTP front end: POST /ask -> service.ask (identity from X-User-Id)
  mcp_server.py  MCP front end (stdio): search_documents, list_documents tools (identity from KA_USER_ID)
  slack_bot.py   Slack front end (Bolt, Socket Mode): @mentions and DMs -> service.ask, replies in a thread
  slack_format.py  Pure functions: markdown -> Slack mrkdwn, source links, message splitting
  slack_admin.py `python -m app.slack_admin link|list`: CLI linking Slack user IDs to app users
data/docs/       Source handbook pages (markdown) + manifest.csv (title, URL, topic, classification)
                 + ATTRIBUTION.md (license; skipped by ingestion)
data/chroma/     Persistent Chroma store (gitignored; rebuilt by ingestion)
data/app.db      SQLite document metadata (gitignored; rebuilt by ingestion)
prompts/         System prompts, versioned by filename (answer_v1.txt)
tests/           pytest suite + test_questions.txt (manual questions with expected behavior)
examples/        hello_claude.py: standalone first Claude API call; not part of the app
slack/           manifest.json: Slack app configuration (scopes, events, Socket Mode)
.github/         CI: runs pytest on every push, with no API keys
```

How the pieces connect:
- Ingestion: `db.load_manifest` replaces the `documents` table from `manifest.csv` -> `load_documents` -> `chunk_document` (heading split, then 1000-char chunks with 150-char overlap) -> `collection.upsert` with ids `"{filename}::{chunk_index}"` and metadata `source`, `heading`, `chunk_index`, plus the document's `title`, `source_url`, `topic` and `classification`. Embeddings come from Chroma's default embedding function, at both ingest and query time.
- Answering (`service.ask`): `service.get_user` looks up the caller in the `users` table (`UnauthorizedError` if missing or unknown) -> `db.effective_classifications(role, audience)` -> `retrieve` -> `format_documents` wraps chunks in numbered `<document index="N">` blocks -> `client.messages.create` with the system prompt from `prompts/` -> a dict that `main.py` turns into `AskResponse` (answer, sources with `source_url` and `classification`, user_id, role, model, prompt_version, token counts).
- Front ends are thin. `main.py`, `mcp_server.py` and `slack_bot.py` read the identity from their transport (X-User-Id header / KA_USER_ID env var / Slack user ID, which `service.get_user` resolves through `slack_users`), call `service.ask` / `service.search` / `service.list_documents` with their `channel`, and translate `ServiceError` into their own error format (`HTTPException` / MCP `ToolError` / a friendly Slack reply).
- Auditing: every service call writes exactly one `audit_log` row through the `service.audited` context manager, tagged with its `channel` (`api`, `mcp`, `slack`). That covers successes, unauthorized calls, upstream errors and unexpected failures; `main.py` also logs `/ask` 422s from its `RequestValidationError` handler. Anthropic API errors become `UpstreamError` (HTTP 502) with a short reason, e.g. "Upstream model error: authentication failed". `http_status` holds the HTTP-equivalent status for non-HTTP channels too.

## Running it

Python 3.12, virtualenv in `.venv/`.

```bash
# Setup (once)
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# .env in the project root (gitignored, never commit it); copy .env.example to start
ANTHROPIC_API_KEY=...
CLAUDE_MODEL=claude-haiku-5-5   # optional; this is the default
SLACK_BOT_TOKEN=xoxb-...        # Slack bot only
SLACK_APP_TOKEN=xapp-...        # Slack bot only; needs the connections:write scope

# Build or refresh the metadata DB and vector store (required before search or /ask)
python -m app.ingest

# Check retrieval without calling Claude
python -m app.search "What BI tool do we use?" --user analyst_user   # default: guest_user

# Run the API server
uvicorn app.main:app --reload
curl -X POST localhost:8000/ask -H 'Content-Type: application/json' \
  -H 'X-User-Id: analyst_user' -d '{"question": "What BI tool do we use?"}'

# Run the MCP server by hand (normally an MCP client launches it; works from any cwd)
KA_USER_ID=analyst_user .venv/bin/python app/mcp_server.py

# Register it with Claude Code for this project (absolute paths; run from the project root)
claude mcp add knowledge-assistant -s local -e KA_USER_ID=analyst_user \
  -- "$PWD/.venv/bin/python" "$PWD/app/mcp_server.py"

# Link Slack users to app users, then run the Slack bot
python -m app.slack_admin link U012ABCDEF analyst_user
python -m app.slack_admin list
python -m app.slack_bot

# Tests (no API key or Chroma store needed)
python -m pytest -q
```

Create the Slack app from `slack/manifest.json`; keep that file in sync if the bot's scopes or events change. It has Socket Mode on, bot scopes `app_mentions:read`, `chat:write` and `im:history`, bot events `app_mention` and `message.im`, and the App Home messages tab enabled for DMs.

Ingestion upserts and never deletes. After removing or shortening a doc in `data/docs/`, delete `data/chroma/` and re-run `python -m app.ingest` so stale chunks don't linger.

## Conventions

- **Keep the layers separate.** `chunking.py` is pure (no I/O, no Chroma). `retrieval.py` only talks to Chroma and returns plain dicts. Identity lookup, role filtering, prompt formatting, Anthropic calls and auditing live only in `service.py`. Front ends (`main.py`, `mcp_server.py`, `slack_bot.py`) must go through `service` and never call `retrieve`, `db` or Anthropic directly. Put new logic in the layer it belongs to.
- **Shared constants have one home.** `CHROMA_DIR`, `COLLECTION_NAME`, `CHUNK_SIZE` and `OVERLAP` are defined in `app/ingest.py`, and paths are built from `BASE_DIR` with `pathlib`. Import them rather than redefining them.
- **Prompts are files, versioned by name.** Don't edit a prompt in place once it's in use. Add `prompts/answer_v2.txt` and bump `PROMPT_VERSION` in `service.py`, so `/ask` responses record which prompt produced them. `tests/test_main.py` checks that the prompt contains the exact fallback string "I don’t know based on the available documents." (with a curly apostrophe).
- **Citation indices must line up.** The `[N]` Claude cites, the `<document index="N">` blocks and `SourceInfo.index` are all 1-based in retrieval order. Keep them in sync if you change formatting.
- **Tests mock external services.** Tests patch `app.service.retrieve` and `app.service.client.messages.create`; they must not hit Chroma or the Claude API. `tests/conftest.py` points every test at a temporary SQLite DB (autouse fixture), so tests never touch `data/app.db`. Slack tests call the handlers with a mocked Slack client but the real service layer. MCP tests drive the server through the SDK's in-process `Client(mcp)`. The one exception is `tests/test_retrieval_integration.py`, which builds a real temporary Chroma collection to prove the access filter runs inside the query; keep it unmocked. Test names describe behavior (`test_ask_returns_502_when_response_has_no_text_block`). Add a test with any behavior change in `chunking.py`, `service.py` or a front end.
- **Style:** type hints on function signatures, modern syntax (`list[dict]`, `str | None`), and docstrings that explain behavior and edge cases. Modules with a CLI document their usage (`python -m app.<module>`) in the module docstring.
- **Models:** the default model is set via `CLAUDE_MODEL` in `service.py`. Use current Claude model IDs (for example `claude-haiku-5-5`, `claude-sonnet-5-5`).
- **Classification fails closed.** Valid values are exactly `public`, `internal` and `restricted` (`db.VALID_CLASSIFICATIONS`); anything else raises `ValueError` and nothing is written. A doc file missing from the manifest is ingested as `restricted` with a printed warning. Add every new doc to `manifest.csv`.
- **Access control.** `db.ROLE_CLASSIFICATIONS` is the only place roles map to classifications (guest: public; analyst: public, internal; data_steward: all three). Roles come from the `users` table, never from the request. Filtering happens in the Chroma `where` clause inside `retrieve()`; never fetch unfiltered and drop chunks afterwards. `retrieve()` has no default for `allowed_classifications`, so every caller must decide access explicitly. Demo users (`guest_user`, `analyst_user`, `steward_user`) are seeded by `db.connect()`.
- **Audience rule.** `db.effective_classifications(role, audience)` is the only place it's applied: a `private` audience (API, MCP, Slack DM) gets the role's access, and a `shared` one (Slack channels and group DMs) gets public documents only, whoever asks, because everyone there sees the reply. `service.ask` has no default for `audience`, so every front end must choose. The result is stored in `audit_log.access_level`, e.g. `public,internal` (NULL for refused callers and older rows).
- **Audit log rules.** Exactly one row per request on every channel; new front ends get this by going through `service`. Never store or log the API key, Slack tokens, request headers or answer text. `db.write_audit` rejects unknown fields, and `record_audit` redacts key- and token-like strings from `error_message` (the Slack bot's log formatter uses the same `service.redact`). An unlinked Slack caller's row holds their Slack ID in `user_id`. A failed audit write is logged with `logger.exception` and must never fail the request. Inspect the log with `sqlite3 -header data/app.db "SELECT * FROM audit_log ORDER BY id DESC LIMIT 20;"`.
- **Schema changes migrate in place.** `data/app.db` already exists on machines, and `CREATE TABLE IF NOT EXISTS` won't change an existing table. Add new columns with a check-then-`ALTER TABLE` migration in `db.connect()` (see `_migrate_audit_log`), with a default that is correct for existing rows.
- **MCP server: never write to stdout.** stdout carries the protocol; log to stderr via `logging`. Keep all paths absolute (built from `__file__`), because MCP clients may launch the server from `/`. The server uses the mcp 2.x API (`MCPServer`, `ToolError` from `mcp.server.mcpserver.exceptions`); 1.x examples using `FastMCP` don't apply.
- **Never commit** `.env`, `.venv/`, `data/chroma/` or `data/app.db`.

## Known gaps

- `X-User-Id` and `KA_USER_ID` are identity claims with no authentication behind them: anyone who knows a user_id can act as that user. It's fine for a demo, but real use needs actual auth (e.g. a signed token, or OAuth for an HTTP MCP transport).
- `list_documents` audit rows store the placeholder `[list_documents]` as the question, since that tool takes no query.
- A Slack message with no question gets a hint and no audit row, since it never reaches the service.
- The Slack bot treats each message on its own; it doesn't read earlier messages in the thread.
- A user whose stored role isn't in `ROLE_CLASSIFICATIONS` gets a 500 from `/ask`, not a 403. No data is retrieved either way.
- There's no relevance cutoff: `/ask` always sends the top 5 chunks, and refusing off-topic questions depends entirely on the prompt.
- `/ask` returns a 500 if the Chroma collection doesn't exist yet. Run ingestion first.
- `tests/test_questions.txt` is a list of questions to check by hand, not an automated test.
