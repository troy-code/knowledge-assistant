"""SQLite store for document metadata and users.

The documents table holds one row per source file (filename, title,
source_url, topic, classification), loaded from data/docs/manifest.csv.
app/ingest.py reloads it on every run and copies these fields onto each
chunk's Chroma metadata.

The users table maps a user_id to a role, and ROLE_CLASSIFICATIONS maps each
role to the document classifications it may retrieve. Demo users are seeded
whenever the database is opened. effective_classifications narrows a role's
access when other people will see the answer.

The slack_users table links a Slack user ID to a user_id (see
app/slack_admin.py).

The audit_log table gets one row per request on every front end (see
app/service.py), tagged with the channel it came through. It never stores API
keys, request headers or answer text.
"""

import csv
import json
import pathlib
import sqlite3

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "data" / "app.db"

VALID_CLASSIFICATIONS = ("public", "internal", "restricted")
# Used for any doc missing from the manifest, so unlisted files fail closed.
DEFAULT_CLASSIFICATION = "restricted"

MANIFEST_COLUMNS = ("filename", "title", "source_url", "topic", "classification")

# The single source of truth for access control: which classifications each
# role may retrieve. A role not listed here has no access.
ROLE_CLASSIFICATIONS: dict[str, tuple[str, ...]] = {
    "guest": ("public",),
    "analyst": ("public", "internal"),
    "data_steward": ("public", "internal", "restricted"),
}

# Who will see an answer: only the person who asked, or other people as well.
AUDIENCE_PRIVATE = "private"
AUDIENCE_SHARED = "shared"

SHARED_AUDIENCE_CLASSIFICATIONS = ("public",)

DEMO_USERS = (
    {"user_id": "guest_user", "display_name": "Guest User", "role": "guest"},
    {"user_id": "analyst_user", "display_name": "Analyst User", "role": "analyst"},
    {"user_id": "steward_user", "display_name": "Steward User", "role": "data_steward"},
)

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

_CREATE_USERS_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL
)
"""

_CREATE_SLACK_USERS_SQL = """
CREATE TABLE IF NOT EXISTS slack_users (
    slack_user_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users (user_id)
)
"""

AUDIT_STATUSES = ("ok", "unauthorized", "upstream_error", "error")
AUDIT_CHANNELS = ("api", "mcp", "slack")

_CREATE_AUDIT_LOG_SQL = """
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    user_id TEXT,
    role TEXT,
    question TEXT NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('ok', 'unauthorized', 'upstream_error', 'error')),
    http_status INTEGER NOT NULL,
    retrieved_sources TEXT,
    num_chunks INTEGER,
    model TEXT,
    prompt_version TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    latency_ms INTEGER,
    error_message TEXT,
    channel TEXT NOT NULL DEFAULT 'api' CHECK (channel IN ('api', 'mcp', 'slack')),
    access_level TEXT
)
"""

# Added to audit_log after it first shipped; see _migrate_audit_log.
_ADD_AUDIT_CHANNEL_SQL = """
ALTER TABLE audit_log
ADD COLUMN channel TEXT NOT NULL DEFAULT 'api' CHECK (channel IN ('api', 'mcp', 'slack'))
"""
_ADD_AUDIT_ACCESS_LEVEL_SQL = "ALTER TABLE audit_log ADD COLUMN access_level TEXT"

AUDIT_COLUMNS = (
    "timestamp",
    "user_id",
    "role",
    "question",
    "status",
    "http_status",
    "retrieved_sources",
    "num_chunks",
    "model",
    "prompt_version",
    "input_tokens",
    "output_tokens",
    "latency_ms",
    "error_message",
    "channel",
    "access_level",
)


def connect(db_path: pathlib.Path | None = None) -> sqlite3.Connection:
    """Open the SQLite database, creating tables and seeding demo users if needed.

    db_path defaults to DB_PATH, looked up at call time so tests can point the
    app at a temporary database by patching db.DB_PATH.
    """
    db_path = db_path or DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    with conn:
        conn.execute(_CREATE_DOCUMENTS_SQL)
        conn.execute(_CREATE_USERS_SQL)
        conn.execute(_CREATE_SLACK_USERS_SQL)
        conn.execute(_CREATE_AUDIT_LOG_SQL)
        _migrate_audit_log(conn)
        seed_demo_users(conn)
    return conn


def _migrate_audit_log(conn: sqlite3.Connection) -> None:
    """Add audit_log columns to databases created before they existed.

    Each runs only when its column is missing. Rows older than channel all came
    through the HTTP API, so its 'api' default is correct for them. Rows older
    than access_level keep NULL, meaning "not recorded".
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(audit_log)")}
    if "channel" not in columns:
        conn.execute(_ADD_AUDIT_CHANNEL_SQL)
    if "access_level" not in columns:
        conn.execute(_ADD_AUDIT_ACCESS_LEVEL_SQL)


def allowed_classifications(role: str) -> list[str]:
    """Return the classifications role may retrieve; raise ValueError for an unknown role."""
    if role not in ROLE_CLASSIFICATIONS:
        raise ValueError(
            f"Unknown role {role!r}; expected one of {', '.join(ROLE_CLASSIFICATIONS)}"
        )
    return list(ROLE_CLASSIFICATIONS[role])


def effective_classifications(role: str, audience: str) -> list[str]:
    """Return the classifications that may be used to answer role for audience.

    Raises ValueError for an unknown role or audience, so a mistake gives no access.
    """
    # The audience rule: an answer may only use documents that everyone who will
    # see it is allowed to read. In a private conversation (the API, MCP, a Slack
    # direct message) that's the asker alone, so their role decides. In a Slack
    # channel everyone sees the reply, including people with less access than the
    # asker and people who join later, so only public documents are used, whoever
    # asks. Otherwise a data steward's question would leak restricted text to the
    # whole channel. This is the only place the rule is applied.
    allowed = allowed_classifications(role)
    if audience == AUDIENCE_PRIVATE:
        return allowed
    if audience == AUDIENCE_SHARED:
        return [c for c in allowed if c in SHARED_AUDIENCE_CLASSIFICATIONS]
    raise ValueError(f"Unknown audience {audience!r}")


def seed_demo_users(conn: sqlite3.Connection) -> None:
    """Insert the demo users if they aren't already present (existing rows are left alone)."""
    for user in DEMO_USERS:
        allowed_classifications(user["role"])
    conn.executemany(
        "INSERT OR IGNORE INTO users (user_id, display_name, role) "
        "VALUES (:user_id, :display_name, :role)",
        DEMO_USERS,
    )


def get_user(conn: sqlite3.Connection, user_id: str) -> dict | None:
    """Return {user_id, display_name, role} for user_id, or None if there is no such user."""
    row = conn.execute(
        "SELECT user_id, display_name, role FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    return dict(row) if row else None


def link_slack_user(conn: sqlite3.Connection, slack_user_id: str, user_id: str) -> None:
    """Link slack_user_id to user_id, replacing any existing link.

    Raises ValueError if user_id isn't in the users table.
    """
    if get_user(conn, user_id) is None:
        raise ValueError(f"Unknown user_id {user_id!r}")
    with conn:
        conn.execute(
            "INSERT INTO slack_users (slack_user_id, user_id) VALUES (?, ?) "
            "ON CONFLICT (slack_user_id) DO UPDATE SET user_id = excluded.user_id",
            (slack_user_id, user_id),
        )


def get_user_by_slack_id(conn: sqlite3.Connection, slack_user_id: str) -> dict | None:
    """Return the user row linked to slack_user_id, or None if it isn't linked."""
    row = conn.execute(
        "SELECT u.user_id, u.display_name, u.role FROM slack_users s "
        "JOIN users u ON u.user_id = s.user_id WHERE s.slack_user_id = ?",
        (slack_user_id,),
    ).fetchone()
    return dict(row) if row else None


def list_slack_users(conn: sqlite3.Connection) -> list[dict]:
    """Return {slack_user_id, user_id, role} for every link, ordered by slack_user_id."""
    rows = conn.execute(
        "SELECT s.slack_user_id, s.user_id, u.role FROM slack_users s "
        "LEFT JOIN users u ON u.user_id = s.user_id ORDER BY s.slack_user_id"
    ).fetchall()
    return [dict(row) for row in rows]


def write_audit(conn: sqlite3.Connection, entry: dict) -> None:
    """Insert one audit_log row.

    entry holds AUDIT_COLUMNS; missing keys are stored as NULL and unknown keys
    raise ValueError, so callers can't accidentally log extra fields.
    retrieved_sources, if not None, is a list of {"filename", "classification"}
    dicts and is stored as JSON.
    """
    unknown = set(entry) - set(AUDIT_COLUMNS)
    if unknown:
        raise ValueError(f"Unknown audit fields: {', '.join(sorted(unknown))}")

    row = {column: entry.get(column) for column in AUDIT_COLUMNS}
    if row["retrieved_sources"] is not None:
        row["retrieved_sources"] = json.dumps(row["retrieved_sources"])

    columns = ", ".join(AUDIT_COLUMNS)
    placeholders = ", ".join(f":{column}" for column in AUDIT_COLUMNS)
    with conn:
        conn.execute(f"INSERT INTO audit_log ({columns}) VALUES ({placeholders})", row)


def list_documents(conn: sqlite3.Connection, classifications: list[str]) -> list[dict]:
    """Return documents whose classification is in classifications, ordered by filename.

    Filtering happens in the SQL query. An empty classifications list returns [].
    """
    if not classifications:
        return []
    placeholders = ", ".join("?" for _ in classifications)
    rows = conn.execute(
        "SELECT filename, title, source_url, topic, classification FROM documents "
        f"WHERE classification IN ({placeholders}) ORDER BY filename",
        list(classifications),
    ).fetchall()
    return [dict(row) for row in rows]


def get_audit_log(conn: sqlite3.Connection) -> list[dict]:
    """Return every audit_log row, oldest first, with retrieved_sources decoded from JSON."""
    rows = [dict(row) for row in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    for row in rows:
        if row["retrieved_sources"] is not None:
            row["retrieved_sources"] = json.loads(row["retrieved_sources"])
    return rows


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
