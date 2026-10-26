"""Ingest markdown/text docs from data/docs/ into a persistent Chroma collection.

Usage:
    python -m app.ingest
"""

import pathlib

import chromadb

from app.chunking import chunk_document

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "data" / "docs"
CHROMA_DIR = BASE_DIR / "data" / "chroma"
COLLECTION_NAME = "knowledge_assistant"

CHUNK_SIZE = 1000
OVERLAP = 150

DOC_EXTENSIONS = {".md", ".txt"}


def load_documents(docs_dir: pathlib.Path) -> list[tuple[str, str]]:
    """Return (filename, text) pairs for every .md/.txt file in docs_dir."""
    paths = sorted(
        p for p in docs_dir.iterdir() if p.is_file() and p.suffix.lower() in DOC_EXTENSIONS
    )
    return [(p.name, p.read_text(encoding="utf-8")) for p in paths]


def build_chunk_records(
    documents: list[tuple[str, str]],
) -> tuple[list[str], list[str], list[dict]]:
    """Chunk every document and flatten the results into parallel ids/texts/metadatas lists."""
    ids: list[str] = []
    texts: list[str] = []
    metadatas: list[dict] = []

    for filename, text in documents:
        chunks = chunk_document(text, chunk_size=CHUNK_SIZE, overlap=OVERLAP)
        for chunk_index, chunk in enumerate(chunks):
            ids.append(f"{filename}::{chunk_index}")
            texts.append(chunk["text"])
            metadatas.append(
                {
                    "source": filename,
                    "heading": chunk["heading"] or "",
                    "chunk_index": chunk_index,
                }
            )

    return ids, texts, metadatas


def main() -> None:
    documents = load_documents(DOCS_DIR)
    ids, texts, metadatas = build_chunk_records(documents)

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

    print(f"Documents processed: {len(documents)}")
    print(f"Chunks created: {num_chunks}")
    print(f"Average chunk length: {avg_len:.1f} characters")


if __name__ == "__main__":
    main()
