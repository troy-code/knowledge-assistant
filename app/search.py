"""Query the Chroma collection built by app/ingest.py.

Usage:
    python -m app.search "your question"
"""

import argparse
import sys

from chromadb.errors import NotFoundError

from app.ingest import CHROMA_DIR, COLLECTION_NAME
from app.retrieval import DEFAULT_TOP_K, retrieve

PREVIEW_CHARS = 200


def main() -> None:
    parser = argparse.ArgumentParser(description="Search the ingested knowledge base.")
    parser.add_argument("question", help="The question to search for")
    args = parser.parse_args()

    try:
        chunks = retrieve(args.question, top_k=DEFAULT_TOP_K)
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
        print(f"{rank}. {chunk['source']} — {heading} (distance: {chunk['distance']:.4f})")
        print(f"   {preview}")
        print()


if __name__ == "__main__":
    main()
