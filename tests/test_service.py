from unittest.mock import patch

import pytest

from app import db, service

MANIFEST = (
    "filename,title,source_url,topic,classification\n"
    "public.md,Public,https://example.com/public,t,public\n"
    "internal.md,Internal,https://example.com/internal,t,internal\n"
    "restricted.md,Restricted,https://example.com/restricted,t,restricted\n"
)

CHUNK = {
    "text": "Some public text.",
    "source": "public.md",
    "heading": "Intro",
    "source_url": "https://example.com/public",
    "classification": "public",
    "distance": 0.3,
}


@pytest.fixture
def loaded_manifest(tmp_path):
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(MANIFEST, encoding="utf-8")
    conn = db.connect()
    try:
        db.load_manifest(conn, manifest)
    finally:
        conn.close()


def _audit_rows() -> list[dict]:
    conn = db.connect()
    try:
        return db.get_audit_log(conn)
    finally:
        conn.close()


ROLE_CASES = [
    ("guest_user", "guest", ["public"]),
    ("analyst_user", "analyst", ["public", "internal"]),
    ("steward_user", "data_steward", ["public", "internal", "restricted"]),
]


@pytest.mark.parametrize("user_id, role, allowed", ROLE_CASES)
def test_search_filters_retrieval_by_users_role(user_id, role, allowed):
    with patch("app.service.retrieve", return_value=[]) as mock_retrieve:
        result = service.search(user_id, "anything", 4, channel="mcp")

    mock_retrieve.assert_called_once_with("anything", allowed, top_k=4)
    assert result["role"] == role


@pytest.mark.parametrize("user_id, role, allowed", ROLE_CASES)
def test_ask_filters_retrieval_by_users_role(user_id, role, allowed):
    with (
        patch("app.service.retrieve", return_value=[]) as mock_retrieve,
        patch("app.service.client.messages.create") as mock_create,
    ):
        response = mock_create.return_value
        response.model = "claude-haiku-5-5"
        response.usage.input_tokens = 1
        response.usage.output_tokens = 1
        response.content = []  # no text block: stops with an UpstreamError after retrieval
        with pytest.raises(service.UpstreamError):
            service.ask(user_id, "anything", channel="api", audience="private")

    mock_retrieve.assert_called_once_with("anything", allowed, top_k=service.TOP_K)


@pytest.mark.parametrize(
    "user_id, expected",
    [
        ("guest_user", ["public.md"]),
        ("analyst_user", ["internal.md", "public.md"]),
        ("steward_user", ["internal.md", "public.md", "restricted.md"]),
    ],
)
def test_list_documents_returns_only_documents_the_role_may_see(
    loaded_manifest, user_id, expected
):
    result = service.list_documents(user_id, channel="mcp")

    assert [d["filename"] for d in result["documents"]] == expected


def test_search_writes_one_audit_row_with_channel_mcp():
    with patch("app.service.retrieve", return_value=[CHUNK]):
        result = service.search("guest_user", "public stuff", 5, channel="mcp")

    assert result["chunks"] == [
        {
            "text": "Some public text.",
            "filename": "public.md",
            "heading": "Intro",
            "source_url": "https://example.com/public",
            "classification": "public",
            "distance": 0.3,
        }
    ]
    rows = _audit_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["channel"] == "mcp"
    assert row["status"] == "ok"
    assert row["http_status"] == 200
    assert row["user_id"] == "guest_user"
    assert row["role"] == "guest"
    assert row["question"] == "public stuff"
    assert row["retrieved_sources"] == [{"filename": "public.md", "classification": "public"}]
    assert row["num_chunks"] == 1
    # search never calls Claude.
    assert row["model"] is None
    assert row["input_tokens"] is None


@pytest.mark.parametrize("user_id", [None, "", "mallory"])
def test_search_refuses_missing_or_unknown_user_and_audits_it(user_id):
    with patch("app.service.retrieve") as mock_retrieve:
        with pytest.raises(service.UnauthorizedError):
            service.search(user_id, "q", 5, channel="mcp")

    mock_retrieve.assert_not_called()
    rows = _audit_rows()
    assert len(rows) == 1
    assert rows[0]["status"] == "unauthorized"
    assert rows[0]["channel"] == "mcp"
    assert rows[0]["role"] is None


def test_missing_identity_message_names_the_channels_identity_source():
    with pytest.raises(service.UnauthorizedError, match="KA_USER_ID"):
        service.search(None, "q", 5, channel="mcp")
    with pytest.raises(service.UnauthorizedError, match="X-User-Id"):
        service.search(None, "q", 5, channel="api")


def test_unknown_channel_is_rejected():
    with pytest.raises(ValueError, match="carrier-pigeon"):
        service.search("guest_user", "q", 5, channel="carrier-pigeon")
