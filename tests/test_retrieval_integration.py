"""Integration test: retrieve() against a real (temporary) Chroma collection.

Chroma is deliberately not mocked here, so this checks that the classification
filter is applied inside the query itself.
"""

import chromadb
import pytest

from app import db
from app.ingest import COLLECTION_NAME
from app.retrieval import retrieve

CHUNKS = {
    "public.md::0": ("public", "The data team publishes a public roadmap every quarter."),
    "internal.md::0": ("internal", "The data team's internal on-call rotation changes weekly."),
    "restricted.md::0": ("restricted", "Restricted: the data team's warehouse admin credentials."),
}


@pytest.fixture
def chroma_dir(tmp_path):
    client = chromadb.PersistentClient(path=str(tmp_path))
    collection = client.get_or_create_collection(COLLECTION_NAME)
    collection.add(
        ids=list(CHUNKS),
        documents=[text for _, text in CHUNKS.values()],
        metadatas=[
            {
                "source": chunk_id.split("::")[0],
                "heading": "",
                "chunk_index": 0,
                "title": chunk_id,
                "source_url": f"https://example.com/{classification}",
                "topic": "test",
                "classification": classification,
            }
            for chunk_id, (classification, _) in CHUNKS.items()
        ],
    )
    return tmp_path


@pytest.mark.parametrize(
    "role, expected",
    [
        ("guest", {"public"}),
        ("analyst", {"public", "internal"}),
        ("data_steward", {"public", "internal", "restricted"}),
    ],
)
def test_each_role_retrieves_only_allowed_classifications(chroma_dir, role, expected):
    # top_k exceeds the collection size, so anything not returned was filtered out.
    chunks = retrieve(
        "What does the data team do?",
        db.allowed_classifications(role),
        top_k=10,
        chroma_dir=chroma_dir,
    )

    assert {c["classification"] for c in chunks} == expected
    assert {c["source"] for c in chunks} == {f"{c}.md" for c in expected}


def test_no_allowed_classifications_retrieves_nothing(chroma_dir):
    assert retrieve("What does the data team do?", [], top_k=10, chroma_dir=chroma_dir) == []
