"""Tests for the MCP front end, using the SDK's in-process Client over the real protocol."""

from unittest.mock import patch

import pytest
from mcp import Client

from app import db
from app.mcp_server import mcp

CHUNK = {
    "text": "Internal runbook text.",
    "source": "internal.md",
    "heading": "Runbook",
    "source_url": "https://example.com/internal",
    "classification": "internal",
    "distance": 0.4,
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _audit_rows() -> list[dict]:
    conn = db.connect()
    try:
        return db.get_audit_log(conn)
    finally:
        conn.close()


def _error_text(result) -> str:
    return " ".join(block.text for block in result.content)


@pytest.mark.anyio
async def test_server_exposes_two_read_only_tools():
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert set(tools) == {"search_documents", "list_documents"}
    top_k = tools["search_documents"].input_schema["properties"]["top_k"]
    assert top_k["default"] == 5
    assert tools["search_documents"].input_schema["required"] == ["query"]
    assert all(tool.annotations.read_only_hint for tool in tools.values())


@pytest.mark.anyio
async def test_search_documents_returns_chunks_for_configured_user(monkeypatch):
    monkeypatch.setenv("KA_USER_ID", "analyst_user")

    with patch("app.service.retrieve", return_value=[CHUNK]) as mock_retrieve:
        async with Client(mcp) as client:
            result = await client.call_tool("search_documents", {"query": "runbook", "top_k": 3})

    assert not result.is_error
    assert result.structured_content == {
        "result": [
            {
                "text": "Internal runbook text.",
                "filename": "internal.md",
                "heading": "Runbook",
                "source_url": "https://example.com/internal",
                "classification": "internal",
            }
        ]
    }
    mock_retrieve.assert_called_once_with("runbook", ["public", "internal"], top_k=3)

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["channel"] == "mcp"
    assert rows[0]["status"] == "ok"
    assert rows[0]["user_id"] == "analyst_user"
    assert rows[0]["role"] == "analyst"


@pytest.mark.anyio
@pytest.mark.parametrize("tool, args", [("search_documents", {"query": "q"}), ("list_documents", {})])
async def test_unknown_ka_user_id_is_refused_and_audited(monkeypatch, tool, args):
    monkeypatch.setenv("KA_USER_ID", "mallory")

    with patch("app.service.retrieve") as mock_retrieve:
        async with Client(mcp) as client:
            result = await client.call_tool(tool, args)

    assert result.is_error
    assert "Unauthorized: unknown user 'mallory'" in _error_text(result)
    mock_retrieve.assert_not_called()

    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "unauthorized"
    assert rows[0]["channel"] == "mcp"
    assert rows[0]["user_id"] == "mallory"
    assert rows[0]["role"] is None


@pytest.mark.anyio
async def test_missing_ka_user_id_is_refused_and_audited(monkeypatch):
    monkeypatch.delenv("KA_USER_ID", raising=False)

    async with Client(mcp) as client:
        result = await client.call_tool("search_documents", {"query": "q"})

    assert result.is_error
    assert "KA_USER_ID environment variable is not set" in _error_text(result)
    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "unauthorized"
    assert rows[0]["user_id"] is None


@pytest.mark.anyio
async def test_list_documents_is_filtered_by_role(monkeypatch, tmp_path):
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        "filename,title,source_url,topic,classification\n"
        "public.md,Public,https://example.com/public,t,public\n"
        "restricted.md,Restricted,https://example.com/restricted,t,restricted\n",
        encoding="utf-8",
    )
    conn = db.connect()
    db.load_manifest(conn, manifest)
    conn.close()
    monkeypatch.setenv("KA_USER_ID", "guest_user")

    async with Client(mcp) as client:
        result = await client.call_tool("list_documents", {})

    assert not result.is_error
    assert [d["filename"] for d in result.structured_content["result"]] == ["public.md"]


@pytest.mark.anyio
async def test_top_k_above_limit_is_rejected_before_the_tool_runs(monkeypatch):
    monkeypatch.setenv("KA_USER_ID", "analyst_user")

    with patch("app.service.retrieve") as mock_retrieve:
        async with Client(mcp) as client:
            result = await client.call_tool("search_documents", {"query": "q", "top_k": 500})

    assert result.is_error
    mock_retrieve.assert_not_called()
