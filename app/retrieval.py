"""Chroma query logic shared by app/search.py and the /ask endpoint in app/main.py.

No prompt formatting or Anthropic-specific logic lives here — this module is
purely "ask Chroma for the most relevant chunks and hand back plain dicts."
"""

import pathlib

import chromadb

from app.db import DEFAULT_CLASSIFICATION
from app.ingest import CHROMA_DIR, COLLECTION_NAME

DEFAULT_TOP_K = 3


def retrieve(
    question: str,
    allowed_classifications: list[str],
    top_k: int = DEFAULT_TOP_K,
    chroma_dir: pathlib.Path = CHROMA_DIR,
) -> list[dict]:
    """Query the persistent Chroma collection for the chunks most relevant to `question`.

    Only chunks whose classification is in allowed_classifications are
    searched: the filter is a `where` clause inside the Chroma query, so
    disallowed chunks are never retrieved (not fetched and then dropped). An
    empty allowed_classifications returns [] without querying, and chunks with
    no classification metadata never match.

    Returns a list of {"text": str, "source": str, "heading": str, "source_url": str,
    "classification": str, "distance": float} dicts, ordered from most to least
    relevant (lowest distance first). Raises chromadb.errors.NotFoundError if
    the collection hasn't been created yet (run `python -m app.ingest` first).
    """
    if not allowed_classifications:
        return []

    client = chromadb.PersistentClient(path=str(chroma_dir))
    collection = client.get_collection(COLLECTION_NAME)
    results = collection.query(
        query_texts=[question],
        n_results=top_k,
        where={"classification": {"$in": list(allowed_classifications)}},
    )

    documents = results["documents"][0]
    metadatas = results["metadatas"][0]
    distances = results["distances"][0]

    return [
        {
            "text": text,
            "source": metadata.get("source", "?"),
            "heading": metadata.get("heading") or "",
            "source_url": metadata.get("source_url") or "",
            "classification": metadata.get("classification") or DEFAULT_CLASSIFICATION,
            "distance": distance,
        }
        for text, metadata, distance in zip(documents, metadatas, distances)
    ]
