"""Query the Chroma collection built by app/ingest.py.

Usage:
    python -m app.search "your question"
"""

import argparse
import sys

import chromadb
from chromadb.errors import NotFoundError

from app.ingest import CHROMA_DIR, COLLECTION_NAME

TOP_K = 3
PREVIEW_CHARS = 200


def search(question: str, top_k: int = TOP_K) -> dict:
    """Query the persistent Chroma collection and return the raw query result."""
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    collection = client.get_collection(COLLECTION_NAME)
    return collection.query(query_texts=[question], n_results=top_k)


def main() -> None:
    parser = argparse.ArgumentParser(description="Search the ingested knowledge base.")
    parser.add_argument("question", help="The question to search for")
    args = parser.parse_args()

    try:
        results = search(args.question)
    except NotFoundError:
        print(
            f"Collection '{COLLECTION_NAME}' not found at {CHROMA_DIR}. "
            "Run `python -m app.ingest` first.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    documents = results["documents"][0]
    metadatas = results["metadatas"][0]
    distances = results["distances"][0]

    if not documents:
        print("No results found.")
        return

    for rank, (text, metadata, distance) in enumerate(
        zip(documents, metadatas, distances), start=1
    ):
        source = metadata.get("source", "?")
        heading = metadata.get("heading") or "(no heading)"
        preview = text[:PREVIEW_CHARS].replace("\n", " ")
        print(f"{rank}. {source} — {heading} (distance: {distance:.4f})")
        print(f"   {preview}")
        print()


if __name__ == "__main__":
    main()
