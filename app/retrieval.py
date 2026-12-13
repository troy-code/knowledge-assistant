"""Chroma query logic shared by app/search.py and the /ask endpoint in app/main.py.

No prompt formatting or Anthropic-specific logic lives here — this module is
purely "ask Chroma for the most relevant chunks and hand back plain dicts."
"""

import chromadb

from app.db import DEFAULT_CLASSIFICATION
from app.ingest import CHROMA_DIR, COLLECTION_NAME

DEFAULT_TOP_K = 3


def retrieve(question: str, top_k: int = DEFAULT_TOP_K) -> list[dict]:
    """Query the persistent Chroma collection for the chunks most relevant to `question`.

    Returns a list of {"text": str, "source": str, "heading": str, "source_url": str,
    "classification": str, "distance": float} dicts, ordered from most to least
    relevant (lowest distance first). Chunks with no classification in their
    metadata (ingested before the manifest was used) are reported as
    "restricted". Raises
    chromadb.errors.NotFoundError if the collection hasn't been created yet
    (run `python -m app.ingest` first).
    """
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    collection = client.get_collection(COLLECTION_NAME)
    results = collection.query(query_texts=[question], n_results=top_k)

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
