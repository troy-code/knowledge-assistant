import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import PROMPT_PATH, PROMPT_VERSION, app

ANALYST = {"X-User-Id": "analyst_user"}


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Point the app at a fresh SQLite DB (seeded with the demo users) for each test."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")


def _mock_claude_response(text: str, model: str = "claude-haiku-5-5"):
    mock_text_block = MagicMock()
    mock_text_block.type = "text"
    mock_text_block.text = text

    mock_response = MagicMock()
    mock_response.content = [mock_text_block]
    mock_response.model = model
    mock_response.usage.input_tokens = 12
    mock_response.usage.output_tokens = 8
    return mock_response


def test_ask_returns_answer_and_sources_for_retrieved_chunks():
    mock_chunks = [
        {
            "text": "RAG combines retrieval with generation. " * 10,
            "source": "rag-overview.md",
            "heading": "What is RAG?",
            "source_url": "https://example.com/rag-overview",
            "classification": "public",
            "distance": 0.21,
        },
        {
            "text": "Chunking splits documents before embedding.",
            "source": "ingest-notes.md",
            "heading": "Chunking",
            "source_url": "https://example.com/ingest-notes",
            "classification": "internal",
            "distance": 0.35,
        },
    ]
    mock_response = _mock_claude_response("RAG combines retrieval with generation [1].")

    with (
        patch("app.main.retrieve", return_value=mock_chunks) as mock_retrieve,
        patch("app.main.client.messages.create", return_value=mock_response) as mock_create,
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=ANALYST)

    assert resp.status_code == 200
    data = resp.json()

    assert data["answer"] == "RAG combines retrieval with generation [1]."
    assert data["model"] == "claude-haiku-5-5"
    assert data["prompt_version"] == "answer_v1"
    assert data["input_tokens"] == 12
    assert data["output_tokens"] == 8
    assert data["user_id"] == "analyst_user"
    assert data["role"] == "analyst"

    assert data["sources"] == [
        {
            "index": 1,
            "filename": "rag-overview.md",
            "heading": "What is RAG?",
            "source_url": "https://example.com/rag-overview",
            "classification": "public",
            "distance": 0.21,
            "preview": mock_chunks[0]["text"][:200],
        },
        {
            "index": 2,
            "filename": "ingest-notes.md",
            "heading": "Chunking",
            "source_url": "https://example.com/ingest-notes",
            "classification": "internal",
            "distance": 0.35,
            "preview": mock_chunks[1]["text"][:200],
        },
    ]

    mock_retrieve.assert_called_once_with("What is RAG?", ["public", "internal"], top_k=5)
    mock_create.assert_called_once()

    # The documents Claude was shown should be numbered to match the citation
    # indices in `sources`, and carry each chunk's source + heading + text.
    call_kwargs = mock_create.call_args.kwargs
    user_message = call_kwargs["messages"][0]["content"]
    assert '<document index="1">' in user_message
    assert "<source>rag-overview.md — What is RAG?</source>" in user_message
    assert '<document index="2">' in user_message
    assert "<source>ingest-notes.md — Chunking</source>" in user_message


def test_ask_loads_system_prompt_from_prompt_file():
    expected_system_prompt = Path(PROMPT_PATH).read_text(encoding="utf-8")
    mock_response = _mock_claude_response("An answer.")

    with (
        patch("app.main.retrieve", return_value=[]),
        patch("app.main.client.messages.create", return_value=mock_response) as mock_create,
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "Anything?"}, headers=ANALYST)

    assert resp.status_code == 200
    assert resp.json()["prompt_version"] == PROMPT_VERSION

    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["system"] == expected_system_prompt
    # Sanity-check the prompt actually contains the behavior we rely on.
    assert "I don’t know based on the available documents" in expected_system_prompt


def test_ask_with_no_retrieved_chunks_returns_empty_sources():
    mock_response = _mock_claude_response("I don’t know based on the available documents.")

    with (
        patch("app.main.retrieve", return_value=[]) as mock_retrieve,
        patch("app.main.client.messages.create", return_value=mock_response) as mock_create,
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is the meaning of life?"}, headers=ANALYST)

    assert resp.status_code == 200
    data = resp.json()

    assert data["answer"] == "I don’t know based on the available documents."
    assert data["sources"] == []

    mock_retrieve.assert_called_once_with(
        "What is the meaning of life?", ["public", "internal"], top_k=5
    )
    # Claude should still be called, just with a "no documents" notice instead
    # of any <document> blocks, so it can produce the documented fallback text.
    call_kwargs = mock_create.call_args.kwargs
    user_message = call_kwargs["messages"][0]["content"]
    assert "No relevant documents were found." in user_message
    assert "<document" not in user_message


def test_ask_returns_502_when_response_has_no_text_block():
    mock_response = _mock_claude_response("unused")
    mock_response.content = []  # no text block, e.g. a tool-only or empty response
    mock_response.stop_reason = "max_tokens"

    with (
        patch("app.main.retrieve", return_value=[]),
        patch("app.main.client.messages.create", return_value=mock_response),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=ANALYST)

    assert resp.status_code == 502
    assert "max_tokens" in resp.json()["detail"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-User-Id": ""}],
    ids=["header-absent", "header-empty"],
)
def test_ask_without_user_header_returns_401(headers):
    with (
        patch("app.main.retrieve") as mock_retrieve,
        patch("app.main.client.messages.create") as mock_create,
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=headers)

    assert resp.status_code == 401
    mock_retrieve.assert_not_called()
    mock_create.assert_not_called()


def test_ask_with_unknown_user_returns_401():
    with (
        patch("app.main.retrieve") as mock_retrieve,
        patch("app.main.client.messages.create") as mock_create,
    ):
        client = TestClient(app)
        resp = client.post(
            "/ask", json={"question": "What is RAG?"}, headers={"X-User-Id": "mallory"}
        )

    assert resp.status_code == 401
    assert resp.json()["detail"] == "Unknown user"
    mock_retrieve.assert_not_called()
    mock_create.assert_not_called()


@pytest.mark.parametrize(
    "user_id, role, allowed",
    [
        ("guest_user", "guest", ["public"]),
        ("analyst_user", "analyst", ["public", "internal"]),
        ("steward_user", "data_steward", ["public", "internal", "restricted"]),
    ],
)
def test_ask_retrieves_with_classifications_for_users_role(user_id, role, allowed):
    mock_response = _mock_claude_response("An answer.")

    with (
        patch("app.main.retrieve", return_value=[]) as mock_retrieve,
        patch("app.main.client.messages.create", return_value=mock_response),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "Q?"}, headers={"X-User-Id": user_id})

    assert resp.status_code == 200
    assert resp.json()["user_id"] == user_id
    assert resp.json()["role"] == role
    mock_retrieve.assert_called_once_with("Q?", allowed, top_k=5)


def test_role_in_request_body_is_ignored():
    mock_response = _mock_claude_response("An answer.")

    with (
        patch("app.main.retrieve", return_value=[]) as mock_retrieve,
        patch("app.main.client.messages.create", return_value=mock_response),
    ):
        client = TestClient(app)
        resp = client.post(
            "/ask",
            json={"question": "Q?", "role": "data_steward"},
            headers={"X-User-Id": "guest_user", "X-Role": "data_steward"},
        )

    assert resp.status_code == 200
    assert resp.json()["role"] == "guest"
    mock_retrieve.assert_called_once_with("Q?", ["public"], top_k=5)


def _audit_rows() -> list[dict]:
    conn = db.connect()
    try:
        return db.get_audit_log(conn)
    finally:
        conn.close()


def _auth_error():
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.AuthenticationError(
        "invalid x-api-key",
        response=httpx.Response(401, request=request),
        body={
            "type": "error",
            "error": {"type": "authentication_error", "message": "invalid x-api-key"},
        },
    )


AUDIT_CHUNKS = [
    {
        "text": "Public text.",
        "source": "public-doc.md",
        "heading": "Intro",
        "source_url": "https://example.com/public",
        "classification": "public",
        "distance": 0.2,
    },
    {
        "text": "Internal text.",
        "source": "internal-doc.md",
        "heading": "Runbook",
        "source_url": "https://example.com/internal",
        "classification": "internal",
        "distance": 0.4,
    },
]


def test_successful_ask_writes_one_audit_row():
    answer = "A very specific answer that must not be logged [1]."
    mock_response = _mock_claude_response(answer)

    with (
        patch("app.main.retrieve", return_value=AUDIT_CHUNKS),
        patch("app.main.client.messages.create", return_value=mock_response),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=ANALYST)

    assert resp.status_code == 200
    rows = _audit_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "ok"
    assert row["http_status"] == 200
    assert row["user_id"] == "analyst_user"
    assert row["role"] == "analyst"
    assert row["question"] == "What is RAG?"
    assert row["retrieved_sources"] == [
        {"filename": "public-doc.md", "classification": "public"},
        {"filename": "internal-doc.md", "classification": "internal"},
    ]
    assert row["num_chunks"] == 2
    assert row["model"] == "claude-haiku-5-5"
    assert row["prompt_version"] == PROMPT_VERSION
    assert row["input_tokens"] == 12
    assert row["output_tokens"] == 8
    assert row["latency_ms"] >= 0
    assert row["error_message"] is None
    assert row["timestamp"].endswith("+00:00")
    # The answer text is never stored in any column.
    assert all(answer not in str(value) for value in row.values())


@pytest.mark.parametrize(
    "headers, expected_user_id",
    [({}, None), ({"X-User-Id": "mallory"}, "mallory")],
    ids=["missing-header", "unknown-user"],
)
def test_unauthorized_ask_writes_unauthorized_audit_row(headers, expected_user_id):
    with (
        patch("app.main.retrieve") as mock_retrieve,
        patch("app.main.client.messages.create") as mock_create,
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=headers)

    assert resp.status_code == 401
    mock_retrieve.assert_not_called()
    mock_create.assert_not_called()

    rows = _audit_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "unauthorized"
    assert row["http_status"] == 401
    assert row["user_id"] == expected_user_id
    assert row["role"] is None
    assert row["question"] == "What is RAG?"
    assert row["retrieved_sources"] is None
    assert row["num_chunks"] is None


def test_anthropic_auth_error_returns_502_and_logs_upstream_error(monkeypatch):
    fake_key = "sk-ant-api03-not-a-real-key-0123456789"
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake_key)

    with (
        patch("app.main.retrieve", return_value=AUDIT_CHUNKS),
        patch("app.main.client.messages.create", side_effect=_auth_error()),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"}, headers=ANALYST)

    assert resp.status_code == 502
    assert resp.json()["detail"] == "Upstream model error: authentication failed"

    rows = _audit_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "upstream_error"
    assert row["http_status"] == 502
    assert row["user_id"] == "analyst_user"
    assert row["role"] == "analyst"
    assert row["num_chunks"] == 2
    assert row["input_tokens"] is None
    assert "authentication failed" in row["error_message"]
    assert "AuthenticationError" in row["error_message"]
    assert all(fake_key not in str(value) for value in row.values())


def test_api_key_in_upstream_error_is_redacted_from_audit_log(monkeypatch):
    fake_key = "sk-ant-api03-leaky-key-abcdef"
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake_key)
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    leaky_error = anthropic.BadRequestError(
        f"bad request using key {fake_key}",
        response=httpx.Response(400, request=request),
        body=None,
    )

    with (
        patch("app.main.retrieve", return_value=[]),
        patch("app.main.client.messages.create", side_effect=leaky_error),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "Q?"}, headers=ANALYST)

    assert resp.status_code == 502
    assert fake_key not in resp.text
    row = _audit_rows()[0]
    assert fake_key not in row["error_message"]
    assert "[REDACTED]" in row["error_message"]


def test_no_text_block_is_logged_as_upstream_error():
    mock_response = _mock_claude_response("unused")
    mock_response.content = []
    mock_response.stop_reason = "max_tokens"

    with (
        patch("app.main.retrieve", return_value=[]),
        patch("app.main.client.messages.create", return_value=mock_response),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "Q?"}, headers=ANALYST)

    assert resp.status_code == 502
    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "upstream_error"
    assert rows[0]["http_status"] == 502
    assert "stop_reason=max_tokens" in rows[0]["error_message"]
    assert rows[0]["output_tokens"] == 8


def test_unexpected_failure_returns_500_and_logs_error():
    with (
        patch("app.main.retrieve", side_effect=RuntimeError("chroma exploded")),
        patch("app.main.client.messages.create") as mock_create,
    ):
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post("/ask", json={"question": "Q?"}, headers=ANALYST)

    assert resp.status_code == 500
    mock_create.assert_not_called()
    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["http_status"] == 500
    assert rows[0]["error_message"] == "RuntimeError: chroma exploded"


def test_invalid_request_body_writes_error_audit_row():
    client = TestClient(app)
    resp = client.post("/ask", json={"not_a_question": 1}, headers=ANALYST)

    assert resp.status_code == 422
    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["http_status"] == 422
    assert rows[0]["question"] == ""


def test_audit_write_failure_does_not_break_request(caplog):
    mock_response = _mock_claude_response("An answer.")

    with (
        patch("app.main.retrieve", return_value=[]),
        patch("app.main.client.messages.create", return_value=mock_response),
        patch("app.main.db.write_audit", side_effect=RuntimeError("disk full")),
        caplog.at_level(logging.ERROR, logger="app.main"),
    ):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "Q?"}, headers=ANALYST)

    assert resp.status_code == 200
    assert resp.json()["answer"] == "An answer."
    assert "Failed to write audit log row" in caplog.text
    assert "disk full" in caplog.text
