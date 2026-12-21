"""Ingest markdown/text docs from data/docs/ into a persistent Chroma collection.

Loads data/docs/manifest.csv into the SQLite documents table first (see
app/db.py), then copies each document's title, source_url, topic and
classification onto every chunk's metadata. Files missing from the manifest
are treated as "restricted".

Usage:
    python -m app.ingest
"""

import pathlib
from collections import Counter

import chromadb

from app import db
from app.chunking import chunk_document

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "data" / "docs"
MANIFEST_PATH = DOCS_DIR / "manifest.csv"
CHROMA_DIR = BASE_DIR / "data" / "chroma"
COLLECTION_NAME = "knowledge_assistant"

CHUNK_SIZE = 1000
OVERLAP = 150

DOC_EXTENSIONS = {".md", ".txt"}
# Licensing information about the docs, not a doc to search.
ATTRIBUTION_FILENAME = "ATTRIBUTION.md"


def load_documents(docs_dir: pathlib.Path) -> list[tuple[str, str]]:
    """Return (filename, text) pairs for every .md/.txt file in docs_dir except ATTRIBUTION.md."""
    paths = sorted(
        p
        for p in docs_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() in DOC_EXTENSIONS
        and p.name != ATTRIBUTION_FILENAME
    )
    return [(p.name, p.read_text(encoding="utf-8")) for p in paths]


def document_metadata(filename: str, doc_metadata: dict[str, dict]) -> dict:
    """Return the manifest metadata for filename, failing closed if it isn't listed.

    A file missing from the manifest gets classification "restricted" (with a
    printed warning), its filename as title, and empty source_url/topic. Chroma
    metadata can't hold None, hence the empty strings.
    """
    if filename in doc_metadata:
        meta = doc_metadata[filename]
        return {
            "title": meta["title"],
            "source_url": meta["source_url"],
            "topic": meta["topic"],
            "classification": db.validate_classification(meta["classification"], filename),
        }

    print(
        f"WARNING: {filename} is not in the manifest; "
        f"classifying as {db.DEFAULT_CLASSIFICATION!r}"
    )
    return {
        "title": filename,
        "source_url": "",
        "topic": "",
        "classification": db.DEFAULT_CLASSIFICATION,
    }


def build_chunk_records(
    documents: list[tuple[str, str]],
    doc_metadata: dict[str, dict],
) -> tuple[list[str], list[str], list[dict]]:
    """Chunk every document and flatten the results into parallel ids/texts/metadatas lists.

    doc_metadata maps filename -> manifest fields (see db.get_documents); those
    fields are added to every chunk of that document.
    """
    ids: list[str] = []
    texts: list[str] = []
    metadatas: list[dict] = []

    for filename, text in documents:
        meta = document_metadata(filename, doc_metadata)
        chunks = chunk_document(text, chunk_size=CHUNK_SIZE, overlap=OVERLAP)
        for chunk_index, chunk in enumerate(chunks):
            ids.append(f"{filename}::{chunk_index}")
            texts.append(chunk["text"])
            metadatas.append(
                {
                    "source": filename,
                    "heading": chunk["heading"] or "",
                    "chunk_index": chunk_index,
                    **meta,
                }
            )

    return ids, texts, metadatas


def main() -> None:
    conn = db.connect()
    try:
        num_manifest_rows = db.load_manifest(conn, MANIFEST_PATH)
        doc_metadata = db.get_documents(conn)
    finally:
        conn.close()

    documents = load_documents(DOCS_DIR)
    ids, texts, metadatas = build_chunk_records(documents, doc_metadata)

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    # No embedding_function specified -> Chroma's default embedding function.
    collection = client.get_or_create_collection(COLLECTION_NAME)

    if ids:
        # upsert (not add) so rerunning this script updates existing chunks
        # in place instead of creating duplicates, since ids are stable
        # (filename + chunk index).
        collection.upsert(ids=ids, documents=texts, metadatas=metadatas)

    num_chunks = len(texts)
    avg_len = (sum(len(t) for t in texts) / num_chunks) if num_chunks else 0.0

    print(f"Manifest rows loaded: {num_manifest_rows}")
    print(f"Documents processed: {len(documents)}")
    print(f"Chunks created: {num_chunks}")
    print(f"Average chunk length: {avg_len:.1f} characters")

    counts = Counter(m["classification"] for m in metadatas)
    print("Chunks by classification:")
    for classification in db.VALID_CLASSIFICATIONS:
        print(f"  {classification}: {counts[classification]}")


if __name__ == "__main__":
    main()
