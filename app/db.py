"""SQLite store for per-document metadata loaded from data/docs/manifest.csv.

The documents table holds one row per source file (filename, title,
source_url, topic, classification). app/ingest.py reloads it on every run and
copies these fields onto each chunk's Chroma metadata.
"""

import csv
import pathlib
import sqlite3

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "app.db"

VALID_CLASSIFICATIONS = ("public", "internal", "restricted")
# Used for any doc missing from the manifest, so unlisted files fail closed.
DEFAULT_CLASSIFICATION = "restricted"

MANIFEST_COLUMNS = ("filename", "title", "source_url", "topic", "classification")

_CREATE_DOCUMENTS_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    filename TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_url TEXT NOT NULL,
    topic TEXT NOT NULL,
    classification TEXT NOT NULL
        CHECK (classification IN ('public', 'internal', 'restricted'))
)
"""


def connect(db_path: pathlib.Path = DB_PATH) -> sqlite3.Connection:
    """Open the SQLite database at db_path, creating the documents table if needed."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_DOCUMENTS_SQL)
    return conn


def validate_classification(value: str, filename: str) -> str:
    """Return value unchanged if it's a known classification, else raise ValueError."""
    if value not in VALID_CLASSIFICATIONS:
        raise ValueError(
            f"Invalid classification {value!r} for {filename!r}; "
            f"expected one of {', '.join(VALID_CLASSIFICATIONS)}"
        )
    return value


def read_manifest(manifest_path: pathlib.Path) -> list[dict]:
    """Parse and validate manifest.csv into a list of row dicts.

    Raises ValueError if a required column is missing or any row has a
    classification other than public, internal or restricted. Leading and
    trailing whitespace is stripped from every value; no other normalization
    (e.g. lowercasing) is applied.
    """
    with manifest_path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in MANIFEST_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{manifest_path} is missing columns: {', '.join(missing)}")

        rows = []
        for raw in reader:
            row = {c: (raw[c] or "").strip() for c in MANIFEST_COLUMNS}
            validate_classification(row["classification"], row["filename"])
            rows.append(row)
    return rows


def load_manifest(conn: sqlite3.Connection, manifest_path: pathlib.Path) -> int:
    """Replace every row in the documents table with the contents of manifest_path.

    The whole manifest is validated before anything is written, and the delete
    and inserts run in one transaction, so an invalid manifest leaves the
    existing rows untouched. Returns the number of rows loaded.
    """
    rows = read_manifest(manifest_path)
    with conn:
        conn.execute("DELETE FROM documents")
        conn.executemany(
            "INSERT INTO documents (filename, title, source_url, topic, classification) "
            "VALUES (:filename, :title, :source_url, :topic, :classification)",
            rows,
        )
    return len(rows)


def get_documents(conn: sqlite3.Connection) -> dict[str, dict]:
    """Return {filename: {title, source_url, topic, classification}} for every document."""
    rows = conn.execute(
        "SELECT filename, title, source_url, topic, classification FROM documents"
    ).fetchall()
    return {
        row["filename"]: {
            "title": row["title"],
            "source_url": row["source_url"],
            "topic": row["topic"],
            "classification": row["classification"],
        }
        for row in rows
    }
