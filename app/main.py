"""HTTP front end: POST /ask over the shared governed path in app/service.py.

This module only handles HTTP concerns: reading X-User-Id, translating
service errors into HTTP errors, and auditing requests rejected by validation
before the handler runs.
"""

from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel

from app import service

app = FastAPI()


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


@app.exception_handler(RequestValidationError)
async def log_invalid_ask_request(request: Request, exc: RequestValidationError):
    """Audit /ask requests rejected by validation (422) before the handler runs."""
    if request.url.path == "/ask":
        body = exc.body if isinstance(exc.body, dict) else {}
        question = body.get("question")
        entry = {
            "timestamp": service.utc_now(),
            "channel": "api",
            "question": question if isinstance(question, str) else "",
            "status": "error",
            "http_status": 422,
            "error_message": "Request validation failed",
        }
        await run_in_threadpool(service.record_audit, entry)
    return await request_validation_exception_handler(request, exc)


@app.post("/ask", response_model=AskResponse)
def ask(
    request: AskRequest, x_user_id: Annotated[str | None, Header()] = None
) -> AskResponse:
    """Answer a question for the user in X-User-Id (see service.ask).

    service.ask writes exactly one audit_log row (channel "api") for every
    call, including 401s, upstream errors and unexpected failures.
    """
    try:
        result = service.ask(
            x_user_id, request.question, channel="api", audience=service.AUDIENCE_PRIVATE
        )
    except service.ServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return AskResponse(**result)
