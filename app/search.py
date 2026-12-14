"""Query the Chroma collection built by app/ingest.py.

Usage:
    python -m app.search "your question" [--user USER_ID]

Results are limited to the classifications the user's role may see (see
db.ROLE_CLASSIFICATIONS). --user defaults to guest_user, the least-privileged
demo user.
"""

import argparse
import sys

from chromadb.errors import NotFoundError

from app import db
from app.ingest import CHROMA_DIR, COLLECTION_NAME
from app.retrieval import DEFAULT_TOP_K, retrieve

PREVIEW_CHARS = 200


def main() -> None:
    parser = argparse.ArgumentParser(description="Search the ingested knowledge base.")
    parser.add_argument("question", help="The question to search for")
    parser.add_argument(
        "--user",
        default="guest_user",
        help="Search as this user_id from the users table (default: guest_user)",
    )
    args = parser.parse_args()

    conn = db.connect()
    try:
        user = db.get_user(conn, args.user)
    finally:
        conn.close()
    if user is None:
        print(f"Unknown user {args.user!r}.", file=sys.stderr)
        raise SystemExit(1)

    allowed = db.allowed_classifications(user["role"])
    print(f"Searching as {user['user_id']} (role: {user['role']}; sees: {', '.join(allowed)})")
    print()

    try:
        chunks = retrieve(args.question, allowed, top_k=DEFAULT_TOP_K)
    except NotFoundError:
        print(
            f"Collection '{COLLECTION_NAME}' not found at {CHROMA_DIR}. "
            "Run `python -m app.ingest` first.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    if not chunks:
        print("No results found.")
        return

    for rank, chunk in enumerate(chunks, start=1):
        heading = chunk["heading"] or "(no heading)"
        preview = chunk["text"][:PREVIEW_CHARS].replace("\n", " ")
        print(
            f"{rank}. {chunk['source']} — {heading} "
            f"[{chunk['classification']}] (distance: {chunk['distance']:.4f})"
        )
        print(f"   {preview}")
        print()


if __name__ == "__main__":
    main()
