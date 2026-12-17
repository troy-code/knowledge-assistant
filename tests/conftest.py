import pytest

from app import db


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Point every test at a fresh SQLite DB (seeded with the demo users), never data/app.db."""
    path = tmp_path / "app.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    return path
