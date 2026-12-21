from app.ingest import build_chunk_records, load_documents


def test_file_missing_from_manifest_defaults_to_restricted(capsys):
    doc_metadata = {
        "listed.md": {
            "title": "Listed Doc",
            "source_url": "https://example.com/listed",
            "topic": "data-team-org",
            "classification": "public",
        }
    }
    documents = [("listed.md", "# Intro\nlisted body"), ("unlisted.md", "# Intro\nsecret body")]

    ids, texts, metadatas = build_chunk_records(documents, doc_metadata)

    by_source = {m["source"]: m for m in metadatas}
    assert by_source["listed.md"]["classification"] == "public"
    assert by_source["listed.md"]["source_url"] == "https://example.com/listed"

    unlisted = by_source["unlisted.md"]
    assert unlisted["classification"] == "restricted"
    assert unlisted["title"] == "unlisted.md"
    assert unlisted["source_url"] == ""
    assert unlisted["topic"] == ""

    out = capsys.readouterr().out
    assert "WARNING: unlisted.md is not in the manifest" in out
    assert out.count("not in the manifest") == 1


def test_every_chunk_of_a_document_carries_its_manifest_metadata():
    doc_metadata = {
        "long.md": {
            "title": "Long Doc",
            "source_url": "https://example.com/long",
            "topic": "data-platform",
            "classification": "internal",
        }
    }
    # Two sections, one long enough to be split into several chunks.
    text = "# A\n" + "x" * 2500 + "\n# B\nshort"

    ids, texts, metadatas = build_chunk_records([("long.md", text)], doc_metadata)

    assert len(metadatas) > 2
    for meta in metadatas:
        assert meta["title"] == "Long Doc"
        assert meta["source_url"] == "https://example.com/long"
        assert meta["topic"] == "data-platform"
        assert meta["classification"] == "internal"


def test_attribution_file_is_not_ingested(tmp_path):
    (tmp_path / "ATTRIBUTION.md").write_text("license", encoding="utf-8")
    (tmp_path / "doc.md").write_text("body", encoding="utf-8")

    assert load_documents(tmp_path) == [("doc.md", "body")]
