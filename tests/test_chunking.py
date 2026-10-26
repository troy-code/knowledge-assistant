import string

from app.chunking import chunk_document, chunk_text, split_into_sections


def test_split_into_sections_by_heading():
    text = (
        "preamble text\n"
        "\n"
        "## First Heading\n"
        "first section body\n"
        "\n"
        "### Second Heading\n"
        "second section body\n"
        "line two\n"
    )

    sections = split_into_sections(text)

    assert [s["heading"] for s in sections] == [None, "First Heading", "Second Heading"]
    assert sections[0]["text"] == "preamble text"
    assert sections[1]["text"] == "first section body"
    assert sections[2]["text"] == "second section body\nline two"


def test_split_into_sections_with_no_headings_returns_single_section():
    text = "just some plain text\nwith no headings at all"

    sections = split_into_sections(text)

    assert len(sections) == 1
    assert sections[0]["heading"] is None
    assert sections[0]["text"] == text


def test_split_into_sections_ignores_headings_inside_code_fences():
    text = (
        "## Real Heading\n"
        "some intro\n"
        "```sql\n"
        "# this looks like a heading but is a SQL comment\n"
        "select 1\n"
        "```\n"
        "more text\n"
    )

    sections = split_into_sections(text)

    assert [s["heading"] for s in sections] == ["Real Heading"]
    assert "# this looks like a heading but is a SQL comment" in sections[0]["text"]


def test_chunk_text_returns_single_chunk_when_short_enough():
    text = "a short piece of text"

    chunks = chunk_text(text, chunk_size=1000, overlap=150)

    assert chunks == [text]


def test_chunk_text_returns_empty_list_for_empty_text():
    assert chunk_text("", chunk_size=1000, overlap=150) == []
    assert chunk_text("   \n\n  ", chunk_size=1000, overlap=150) == []


def test_chunk_text_splits_long_section_into_expected_number_of_chunks():
    # 25 unique characters, chunk_size 10, overlap 3 -> step 7
    text = string.ascii_lowercase[:25]  # "abcdefghijklmnopqrstuvwxy"

    chunks = chunk_text(text, chunk_size=10, overlap=3)

    # starts at 0, 7, 14, 21 -> 4 chunks, each <= chunk_size
    assert len(chunks) == 4
    assert all(len(c) <= 10 for c in chunks)
    assert chunks[0] == "abcdefghij"
    assert chunks[-1] == "vwxy"
    # reassembling the non-overlapping heads covers the whole string
    assert "".join(c[:7] for c in chunks[:-1]) + chunks[-1] == text


def test_chunk_text_overlap_shares_characters_between_consecutive_chunks():
    text = string.ascii_lowercase[:25]
    overlap = 3

    chunks = chunk_text(text, chunk_size=10, overlap=overlap)

    for first, second in zip(chunks, chunks[1:]):
        assert first[-overlap:] == second[:overlap]


def test_chunk_document_combines_section_split_and_long_section_chunking():
    long_body = string.ascii_lowercase[:25]
    text = f"## Short\nok\n## Long\n{long_body}\n"

    chunks = chunk_document(text, chunk_size=10, overlap=3)

    headings = [c["heading"] for c in chunks]
    assert headings == ["Short", "Long", "Long", "Long", "Long"]
    assert chunks[0]["text"] == "ok"
    # the long section was split into 4 chunks, same as chunk_text's own test
    assert [c["text"] for c in chunks[1:]] == chunk_text(long_body, chunk_size=10, overlap=3)
