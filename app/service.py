"""The one governed code path shared by every front end (HTTP API, MCP, Slack).

Each public function looks up the caller's role from the database, retrieves
only what that role may see, and writes exactly one audit_log row tagged with
the channel it came through, whether the call succeeds or fails. Front ends
handle only transport concerns: reading the identity, translating ServiceError
into their own error format, and shaping the response.
"""

import logging
import os
import pathlib
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

import anthropic
from anthropic import Anthropic
from dotenv import load_dotenv

from app import db
from app.db import AUDIENCE_PRIVATE, AUDIENCE_SHARED  # noqa: F401  (for front ends)
from app.retrieval import retrieve

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
# Explicit path so the key is found whatever directory a front end starts in.
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger(__name__)

client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

TOP_K = 5
PROMPT_VERSION = "answer_v1"
PREVIEW_CHARS = 200

PROMPT_PATH = BASE_DIR / "prompts" / f"{PROMPT_VERSION}.txt"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")

ERROR_MESSAGE_MAX_CHARS = 500
# Anthropic API keys and Slack tokens (xoxb-, xapp-, ...).
_SECRET_RE = re.compile(r"(?:sk-ant-|xox[a-z]-|xapp-)[A-Za-z0-9_-]+")

# Where each channel gets the caller's identity, for "missing identity" errors.
IDENTITY_SOURCES = {
    "api": "X-User-Id header",
    "mcp": "KA_USER_ID environment variable",
    "slack": "Slack user ID",
}

# Checked in order, so subclasses (e.g. APITimeoutError) come before their bases.
_UPSTREAM_REASONS: tuple[tuple[type[anthropic.APIError], str], ...] = (
    (anthropic.APITimeoutError, "request timed out"),
    (anthropic.APIConnectionError, "could not connect"),
    (anthropic.AuthenticationError, "authentication failed"),
    (anthropic.PermissionDeniedError, "permission denied"),
    (anthropic.NotFoundError, "model not found (check CLAUDE_MODEL)"),
    (anthropic.RateLimitError, "rate limited"),
    (anthropic.OverloadedError, "overloaded"),
    (anthropic.BadRequestError, "bad request"),
    (anthropic.InternalServerError, "internal server error"),
)


class ServiceError(Exception):
    """A failure the caller should see, with an HTTP-equivalent status and audit status."""

    status_code = 500
    audit_status = "error"

    def __init__(self, detail: str, log_message: str | None = None):
        super().__init__(detail)
        self.detail = detail
        # Extra diagnostics for the audit row only; never shown to the caller.
        self.log_message = log_message or detail


class UnauthorizedError(ServiceError):
    status_code = 401
    audit_status = "unauthorized"


class UpstreamError(ServiceError):
    status_code = 502
    audit_status = "upstream_error"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def redact(text: str) -> str:
    """Remove anything that looks like an Anthropic key or Slack token, plus the configured key."""
    text = _SECRET_RE.sub("[REDACTED]", text)
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return text


def upstream_error_message(exc: anthropic.APIError) -> str:
    """Return the caller-facing message for an Anthropic API error."""
    for error_type, reason in _UPSTREAM_REASONS:
        if isinstance(exc, error_type):
            break
    else:
        status = getattr(exc, "status_code", None)
        reason = f"HTTP {status}" if status else "unexpected error"
    return f"Upstream model error: {reason}"


def record_audit(entry: dict) -> None:
    """Write one audit_log row; never raise, so auditing can't break a request.

    error_message is redacted and truncated before it's stored. A failed write
    is logged (with traceback) to the server log instead.
    """
    try:
        if entry.get("error_message"):
            entry["error_message"] = redact(str(entry["error_message"]))[:ERROR_MESSAGE_MAX_CHARS]
        conn = db.connect()
        try:
            db.write_audit(conn, entry)
        finally:
            conn.close()
    except Exception:
        logger.exception(
            "Failed to write audit log row (channel=%s, status=%s, http_status=%s)",
            entry.get("channel"),
            entry.get("status"),
            entry.get("http_status"),
        )


@contextmanager
def audited(channel: str, user_id: str | None, question: str) -> Iterator[dict]:
    """Yield an audit entry to fill in, and write it as exactly one row on exit.

    The body marks success by setting status "ok" and http_status 200.
    ServiceErrors are recorded with their own status; Anthropic API errors are
    recorded as upstream_error and re-raised as UpstreamError; anything else is
    recorded as error/500 and re-raised unchanged.
    """
    if channel not in db.AUDIT_CHANNELS:
        raise ValueError(f"Unknown channel {channel!r}")

    started = time.perf_counter()
    audit: dict = {
        "timestamp": utc_now(),
        "channel": channel,
        # The claimed id, replaced by the app user_id once the caller is known.
        # For an unknown user it stays as claimed (a Slack ID on the slack
        # channel) and role stays NULL.
        "user_id": user_id or None,
        "question": question,
        "status": "error",
        "http_status": 500,
    }
    try:
        yield audit

    except ServiceError as exc:
        audit["status"] = exc.audit_status
        audit["http_status"] = exc.status_code
        audit["error_message"] = exc.log_message
        raise

    except anthropic.APIError as exc:
        message = upstream_error_message(exc)
        details = [type(exc).__name__]
        if getattr(exc, "status_code", None):
            details.append(f"status={exc.status_code}")
        if getattr(exc, "request_id", None):
            details.append(f"request_id={exc.request_id}")
        audit["status"] = "upstream_error"
        audit["http_status"] = 502
        audit["error_message"] = f"{message} ({', '.join(details)}): {exc}"
        raise UpstreamError(message) from exc

    except Exception as exc:
        audit["error_message"] = f"{type(exc).__name__}: {exc}"
        raise

    finally:
        audit["latency_ms"] = round((time.perf_counter() - started) * 1000)
        record_audit(audit)


def get_user(user_id: str | None, channel: str) -> dict:
    """Return the user row for user_id; raise UnauthorizedError if missing or unknown.

    On the slack channel user_id is a Slack user ID, resolved through the
    slack_users table; on the others it's an app user_id. The role always comes
    from the users table, never from the caller.
    """
    if not user_id:
        raise UnauthorizedError(f"Missing {IDENTITY_SOURCES[channel]}")

    conn = db.connect()
    try:
        if channel == "slack":
            user = db.get_user_by_slack_id(conn, user_id)
        else:
            user = db.get_user(conn, user_id)
    finally:
        conn.close()

    if user is None:
        raise UnauthorizedError(
            "Slack user is not linked to an account" if channel == "slack" else "Unknown user"
        )
    return user


def _authorize(
    audit: dict, user_id: str | None, channel: str, audience: str
) -> tuple[dict, list[str]]:
    """Return (user, classifications they may use for audience), recording both in audit."""
    user = get_user(user_id, channel)
    audit["user_id"] = user["user_id"]
    audit["role"] = user["role"]
    allowed = db.effective_classifications(user["role"], audience)
    audit["access_level"] = ",".join(allowed)
    return user, allowed


def _record_sources(audit: dict, chunks: list[dict]) -> None:
    audit["retrieved_sources"] = [
        {"filename": chunk["source"], "classification": chunk["classification"]}
        for chunk in chunks
    ]
    audit["num_chunks"] = len(chunks)


def format_documents(chunks: list[dict]) -> str:
    """Render retrieved chunks as numbered <document> blocks for the prompt.

    Each block is <document index="N"><source>filename — heading</source>
    <content>...</content></document>, 1-indexed in retrieval order, so the
    index matches the citation numbers ([1], [2], ...) Claude is instructed
    to use.
    """
    if not chunks:
        return "No relevant documents were found."

    blocks = []
    for index, chunk in enumerate(chunks, start=1):
        source = f"{chunk['source']} — {chunk['heading']}"
        blocks.append(
            f'<document index="{index}">'
            f"<source>{source}</source>"
            f"<content>{chunk['text']}</content>"
            f"</document>"
        )
    return "\n".join(blocks)


def ask(user_id: str | None, question: str, channel: str, audience: str) -> dict:
    """Answer question for user_id from the documents their role and audience allow.

    audience says who will see the answer (db.AUDIENCE_PRIVATE or
    db.AUDIENCE_SHARED; see db.effective_classifications). It has no default,
    so every front end has to decide.

    Returns {answer, sources, user_id, role, model, prompt_version,
    input_tokens, output_tokens}, where each source is {index, filename,
    heading, source_url, classification, distance, preview}. Raises
    UnauthorizedError or UpstreamError; writes exactly one audit row either way.
    """
    with audited(channel, user_id, question) as audit:
        user, allowed = _authorize(audit, user_id, channel, audience)
        chunks = retrieve(question, allowed, top_k=TOP_K)
        _record_sources(audit, chunks)

        user_content = f"{format_documents(chunks)}\n\nQuestion: {question}"

        audit["model"] = MODEL
        audit["prompt_version"] = PROMPT_VERSION
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_content}],
        )
        audit["model"] = response.model
        audit["input_tokens"] = response.usage.input_tokens
        audit["output_tokens"] = response.usage.output_tokens

        text_block = next((block for block in response.content if block.type == "text"), None)
        if text_block is None:
            raise UpstreamError(
                "Upstream model error: response contained no text content "
                f"(stop_reason={response.stop_reason})"
            )

        result = {
            "answer": text_block.text,
            "sources": [
                {
                    "index": index,
                    "filename": chunk["source"],
                    "heading": chunk["heading"],
                    "source_url": chunk["source_url"],
                    "classification": chunk["classification"],
                    "distance": chunk["distance"],
                    "preview": chunk["text"][:PREVIEW_CHARS],
                }
                for index, chunk in enumerate(chunks, start=1)
            ],
            "user_id": user["user_id"],
            "role": user["role"],
            "model": response.model,
            "prompt_version": PROMPT_VERSION,
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }
        audit["status"] = "ok"
        audit["http_status"] = 200
        return result


def search(user_id: str | None, query: str, top_k: int, channel: str) -> dict:
    """Retrieve the chunks most relevant to query that user_id's role may see, without Claude.

    Returns {user_id, role, chunks}, where each chunk is {text, filename,
    heading, source_url, classification, distance}. Raises UnauthorizedError;
    writes exactly one audit row either way.
    """
    with audited(channel, user_id, query) as audit:
        if top_k < 1:
            raise ServiceError(f"top_k must be at least 1, got {top_k}")

        user, allowed = _authorize(audit, user_id, channel, AUDIENCE_PRIVATE)
        chunks = retrieve(query, allowed, top_k=top_k)
        _record_sources(audit, chunks)

        result = {
            "user_id": user["user_id"],
            "role": user["role"],
            "chunks": [
                {
                    "text": chunk["text"],
                    "filename": chunk["source"],
                    "heading": chunk["heading"],
                    "source_url": chunk["source_url"],
                    "classification": chunk["classification"],
                    "distance": chunk["distance"],
                }
                for chunk in chunks
            ],
        }
        audit["status"] = "ok"
        audit["http_status"] = 200
        return result


# Stored as the audit row's question for list_documents calls, which have no query.
LIST_DOCUMENTS_QUESTION = "[list_documents]"


def list_documents(user_id: str | None, channel: str) -> dict:
    """List the documents user_id's role may see, from the documents table.

    Returns {user_id, role, documents}, where each document is {filename,
    title, source_url, topic, classification}. Raises UnauthorizedError;
    writes exactly one audit row either way.
    """
    with audited(channel, user_id, LIST_DOCUMENTS_QUESTION) as audit:
        user, allowed = _authorize(audit, user_id, channel, AUDIENCE_PRIVATE)

        conn = db.connect()
        try:
            documents = db.list_documents(conn, allowed)
        finally:
            conn.close()
        audit["retrieved_sources"] = [
            {"filename": d["filename"], "classification": d["classification"]}
            for d in documents
        ]

        audit["status"] = "ok"
        audit["http_status"] = 200
        return {"user_id": user["user_id"], "role": user["role"], "documents": documents}
