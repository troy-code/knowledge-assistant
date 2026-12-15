import logging
import os
import pathlib
import re
import time
from datetime import datetime, timezone
from typing import Annotated

import anthropic
from anthropic import Anthropic
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

from app import db
from app.retrieval import retrieve

load_dotenv()

logger = logging.getLogger(__name__)

app = FastAPI()
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

TOP_K = 5
PROMPT_VERSION = "answer_v1"
PREVIEW_CHARS = 200

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
PROMPT_PATH = BASE_DIR / "prompts" / f"{PROMPT_VERSION}.txt"
SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8")

ERROR_MESSAGE_MAX_CHARS = 500
_API_KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9_-]+")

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


class AskRequest(BaseModel):
    question: str


class SourceInfo(BaseModel):
    index: int
    filename: str
    heading: str
    source_url: str
    classification: str
    distance: float
    preview: str


class AskResponse(BaseModel):
    answer: str
    sources: list[SourceInfo]
    user_id: str
    role: str
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int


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


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def redact(text: str) -> str:
    """Remove anything that looks like an Anthropic API key, including the configured one."""
    text = _API_KEY_RE.sub("[REDACTED]", text)
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if api_key:
        text = text.replace(api_key, "[REDACTED]")
    return text


def upstream_error_message(exc: anthropic.APIError) -> str:
    """Return the client-facing 502 detail for an Anthropic API error."""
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
            "Failed to write audit log row for /ask (status=%s, http_status=%s)",
            entry.get("status"),
            entry.get("http_status"),
        )


def get_current_user(x_user_id: str | None) -> dict:
    """Resolve the X-User-Id header to a user row from the database.

    The role always comes from the users table, never from the request.
    Raises 401 if the header is missing or names no known user.
    """
    if not x_user_id:
        raise HTTPException(status_code=401, detail="Missing X-User-Id header")

    conn = db.connect()
    try:
        user = db.get_user(conn, x_user_id)
    finally:
        conn.close()

    if user is None:
        raise HTTPException(status_code=401, detail="Unknown user")
    return user


@app.exception_handler(RequestValidationError)
async def log_invalid_ask_request(request: Request, exc: RequestValidationError):
    """Audit /ask requests rejected by validation (422) before the handler runs."""
    if request.url.path == "/ask":
        body = exc.body if isinstance(exc.body, dict) else {}
        question = body.get("question")
        entry = {
            "timestamp": utc_now(),
            "question": question if isinstance(question, str) else "",
            "status": "error",
            "http_status": 422,
            "error_message": "Request validation failed",
        }
        await run_in_threadpool(record_audit, entry)
    return await request_validation_exception_handler(request, exc)


@app.post("/ask", response_model=AskResponse)
def ask(
    request: AskRequest, x_user_id: Annotated[str | None, Header()] = None
) -> AskResponse:
    """Answer a question for the user in X-User-Id, writing exactly one audit_log row.

    The row is written in `finally`, so it's recorded for successes, 401s,
    upstream (Anthropic) errors and unexpected failures alike. It never holds
    the API key, request headers or the answer text.
    """
    started = time.perf_counter()
    audit: dict = {
        "timestamp": utc_now(),
        # For an unknown user this is the claimed id; role stays NULL.
        "user_id": x_user_id or None,
        "question": request.question,
        "status": "error",
        "http_status": 500,
    }
    try:
        user = get_current_user(x_user_id)
        audit["role"] = user["role"]

        allowed = db.allowed_classifications(user["role"])
        chunks = retrieve(request.question, allowed, top_k=TOP_K)
        audit["retrieved_sources"] = [
            {"filename": chunk["source"], "classification": chunk["classification"]}
            for chunk in chunks
        ]
        audit["num_chunks"] = len(chunks)

        user_content = f"{format_documents(chunks)}\n\nQuestion: {request.question}"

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
            raise HTTPException(
                status_code=502,
                detail=(
                    "Upstream model error: response contained no text content "
                    f"(stop_reason={response.stop_reason})"
                ),
            )

        sources = [
            SourceInfo(
                index=index,
                filename=chunk["source"],
                heading=chunk["heading"],
                source_url=chunk["source_url"],
                classification=chunk["classification"],
                distance=chunk["distance"],
                preview=chunk["text"][:PREVIEW_CHARS],
            )
            for index, chunk in enumerate(chunks, start=1)
        ]

        result = AskResponse(
            answer=text_block.text,
            sources=sources,
            user_id=user["user_id"],
            role=user["role"],
            model=response.model,
            prompt_version=PROMPT_VERSION,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )
        audit["status"] = "ok"
        audit["http_status"] = 200
        return result

    except HTTPException as exc:
        if exc.status_code == 401:
            audit["status"] = "unauthorized"
        elif exc.status_code == 502:
            audit["status"] = "upstream_error"
        audit["http_status"] = exc.status_code
        audit["error_message"] = exc.detail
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
        raise HTTPException(status_code=502, detail=message) from exc

    except Exception as exc:
        audit["error_message"] = f"{type(exc).__name__}: {exc}"
        raise

    finally:
        audit["latency_ms"] = round((time.perf_counter() - started) * 1000)
        record_audit(audit)
