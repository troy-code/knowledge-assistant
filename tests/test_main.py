from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app


def test_ask_returns_answer_and_token_counts():
    mock_text_block = MagicMock()
    mock_text_block.type = "text"
    mock_text_block.text = "RAG combines retrieval with generation."

    mock_response = MagicMock()
    mock_response.content = [mock_text_block]
    mock_response.model = "claude-haiku-5-5"
    mock_response.usage.input_tokens = 12
    mock_response.usage.output_tokens = 8

    with patch("app.main.client.messages.create", return_value=mock_response) as mock_create:
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["answer"] == "RAG combines retrieval with generation."
    assert data["model"] == "claude-haiku-5-5"
    assert data["input_tokens"] == 12
    assert data["output_tokens"] == 8
    mock_create.assert_called_once()


def test_ask_returns_502_when_response_has_no_text_block():
    mock_response = MagicMock()
    mock_response.content = []  # no text block, e.g. a tool-only or empty response
    mock_response.stop_reason = "max_tokens"

    with patch("app.main.client.messages.create", return_value=mock_response):
        client = TestClient(app)
        resp = client.post("/ask", json={"question": "What is RAG?"})

    assert resp.status_code == 502
    assert "max_tokens" in resp.json()["detail"]
