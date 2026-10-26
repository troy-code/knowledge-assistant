"""Pure functions for splitting markdown/text documents into chunks.

No I/O and no dependency on Chroma or the filesystem — these functions take a
string in and return plain data structures out, which keeps them easy to
unit test independently of app/ingest.py.
"""

import re

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_FENCE_RE = re.compile(r"^\s*```")


def split_into_sections(text: str) -> list[dict]:
    """Split markdown text into sections delimited by ATX headings (#...######).

    Returns a list of {"heading": str | None, "text": str} dicts, in document
    order. Content before the first heading (if any) is returned as a section
    with heading=None. A document with no headings at all returns a single
    section with heading=None. Lines inside fenced code blocks (```...```) are
    never treated as headings, so a "# comment" in a code sample doesn't split
    the document.
    """
    sections: list[dict] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    in_code_block = False

    def flush() -> None:
        body = "\n".join(current_lines).strip("\n")
        if body or current_heading is not None:
            sections.append({"heading": current_heading, "text": body})

    for line in text.splitlines():
        if _FENCE_RE.match(line):
            in_code_block = not in_code_block
            current_lines.append(line)
            continue

        match = None if in_code_block else _HEADING_RE.match(line)
        if match:
            flush()
            current_heading = match.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)

    flush()

    if not sections:
        sections.append({"heading": None, "text": text.strip("\n")})

    return sections


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[str]:
    """Split text into ~chunk_size-character chunks with character overlap.

    Text no longer than chunk_size is returned unsplit as a single-item list.
    Empty (or whitespace-only) text returns an empty list. Each chunk after
    the first starts `chunk_size - overlap` characters into the previous one,
    so consecutive chunks share `overlap` characters of context.
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]

    step = chunk_size - overlap
    n = len(text)
    chunks = []
    start = 0
    while start < n:
        end = min(start + chunk_size, n)
        chunks.append(text[start:end])
        if end == n:
            break
        start += step
    return chunks


def chunk_document(text: str, chunk_size: int = 1000, overlap: int = 150) -> list[dict]:
    """Split a markdown document into heading-aware, size-bounded chunks.

    First splits `text` into sections by heading (see split_into_sections),
    then splits any section longer than chunk_size into overlapping chunks
    (see chunk_text). Returns a flat list of {"heading": str | None, "text":
    str} dicts in document order — the position in this list is each chunk's
    index within the document.
    """
    chunks: list[dict] = []
    for section in split_into_sections(text):
        for piece in chunk_text(section["text"], chunk_size=chunk_size, overlap=overlap):
            chunks.append({"heading": section["heading"], "text": piece})
    return chunks
