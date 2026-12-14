from pathlib import Path
from unittest.mock import MagicMock, patch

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
    mock_response = MagicMock()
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
