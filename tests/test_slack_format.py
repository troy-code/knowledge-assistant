import pytest

from app.slack_format import format_sources, split_message, to_mrkdwn


@pytest.mark.parametrize(
    "markdown, expected",
    [
        ("**bold** and *italic*", "*bold* and _italic_"),
        ("# Title", "*Title*"),
        ("## A **bold** title", "*A bold title*"),
        ("- one\n* two\n  - three", "• one\n• two\n  • three"),
        ("[docs](https://example.com/a?b=1&c=2)", "<https://example.com/a?b=1&amp;c=2|docs>"),
        ("[page](/handbook/x)", "page"),
        ("Tableau [1][2].", "Tableau [1][2]."),
        ("~~old~~", "~old~"),
        ("`a **b**` dim_* and fct_*", "`a **b**` dim_* and fct_*"),
        ("```sql\nselect **1**\n```", "```\nselect **1**\n```"),
        ("[`x`](https://example.com)", "<https://example.com|`x`>"),
        ("| a | b |\n|---|---|", "```\n| a | b |\n|---|---|\n```\n"),
        ("<!channel> a & b", "&lt;!channel&gt; a &amp; b"),
    ],
)
def test_to_mrkdwn_converts_markdown(markdown, expected):
    assert to_mrkdwn(markdown) == expected


def test_format_sources_links_each_source_with_its_classification():
    sources = [
        {
            "index": 1,
            "filename": "a.md",
            "heading": "R&D",
            "source_url": "https://example.com/a",
            "classification": "public",
        },
        {
            "index": 2,
            "filename": "b.md",
            "heading": "",
            "source_url": "",
            "classification": "internal",
        },
    ]
    assert format_sources(sources) == (
        "*Sources*\n[1] <https://example.com/a|a.md — R&amp;D> (public)\n[2] b.md (internal)"
    )
    assert format_sources([]) == ""


def test_split_message_prefers_line_breaks_and_respects_the_limit():
    assert split_message("short") == ["short"]
    assert split_message("aaaa\nbbbb\ncccc", limit=9) == ["aaaa\nbbbb", "cccc"]
    assert split_message("a" * 25, limit=10) == ["a" * 10, "a" * 10, "a" * 5]
