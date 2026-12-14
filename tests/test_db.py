import pytest

from app import db
from app.ingest import build_chunk_records

HEADER = "filename,title,source_url,topic,classification\n"


def _write_manifest(tmp_path, rows: str):
    path = tmp_path / "manifest.csv"
    path.write_text(HEADER + rows, encoding="utf-8")
    return path


def test_load_manifest_replaces_existing_rows(tmp_path):
    conn = db.connect(tmp_path / "app.db")
    first = _write_manifest(tmp_path, "a.md,A,https://example.com/a,t,public\n")
    db.load_manifest(conn, first)

    second = _write_manifest(tmp_path, "b.md,B,https://example.com/b,t,restricted\n")
    assert db.load_manifest(conn, second) == 1

    assert db.get_documents(conn) == {
        "b.md": {
            "title": "B",
            "source_url": "https://example.com/b",
            "topic": "t",
            "classification": "restricted",
        }
    }


@pytest.mark.parametrize("bad_value", ["secret", "Public", "", "confidential"])
def test_invalid_classification_raises(tmp_path, bad_value):
    manifest = _write_manifest(
        tmp_path,
        "ok.md,OK,https://example.com/ok,t,public\n"
        f"bad.md,Bad,https://example.com/bad,t,{bad_value}\n",
    )

    with pytest.raises(ValueError, match="bad.md"):
        db.read_manifest(manifest)


def test_invalid_manifest_leaves_existing_rows_untouched(tmp_path):
    conn = db.connect(tmp_path / "app.db")
    db.load_manifest(conn, _write_manifest(tmp_path, "a.md,A,https://example.com/a,t,internal\n"))

    bad = _write_manifest(tmp_path, "b.md,B,https://example.com/b,t,top-secret\n")
    with pytest.raises(ValueError, match="top-secret"):
        db.load_manifest(conn, bad)

    assert set(db.get_documents(conn)) == {"a.md"}


def test_invalid_classification_in_stored_metadata_raises_at_ingest():
    doc_metadata = {
        "a.md": {"title": "A", "source_url": "", "topic": "", "classification": "secret"}
    }
    with pytest.raises(ValueError, match="secret"):
        build_chunk_records([("a.md", "body")], doc_metadata)


def test_role_classification_mapping():
    assert db.ROLE_CLASSIFICATIONS == {
        "guest": ("public",),
        "analyst": ("public", "internal"),
        "data_steward": ("public", "internal", "restricted"),
    }
    assert db.allowed_classifications("guest") == ["public"]
    assert db.allowed_classifications("analyst") == ["public", "internal"]
    assert db.allowed_classifications("data_steward") == ["public", "internal", "restricted"]


def test_unknown_role_has_no_access():
    with pytest.raises(ValueError, match="admin"):
        db.allowed_classifications("admin")


def test_connect_seeds_demo_users(tmp_path):
    conn = db.connect(tmp_path / "app.db")

    assert db.get_user(conn, "guest_user")["role"] == "guest"
    assert db.get_user(conn, "analyst_user")["role"] == "analyst"
    assert db.get_user(conn, "steward_user")["role"] == "data_steward"
    assert db.get_user(conn, "nobody") is None
