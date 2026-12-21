"""Pure functions that turn an answer into Slack mrkdwn (no I/O, no Slack client)."""

import re
from collections.abc import Callable

# Slack rejects chat.update calls with much more than 4,000 characters of text.
MAX_MESSAGE_CHARS = 3900

_BOLD = "\x01"


def escape(text: str) -> str:
    """Escape Slack's control characters, so text can't create links or @channel pings."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def link(url: str, label: str) -> str:
    """Return a Slack link; label must already be escaped."""
    url = escape(url).replace("|", "%7C").replace(" ", "%20")
    return f"<{url}|{label.replace('|', '¦')}>"


def to_mrkdwn(text: str) -> str:
    """Convert common markdown to Slack mrkdwn.

    Handles headings, bold, italic, strikethrough, bullets and links. Code is
    left as it is, and tables become code blocks because Slack can't render
    them. Links that aren't http(s) (e.g. relative ones) become plain text.
    """
    kept: list[str] = []

    def keep(value: str) -> str:
        """Swap value for a placeholder so later substitutions don't touch it."""
        kept.append(value)
        return f"\x00{len(kept) - 1}\x00"

    def convert_link(match: re.Match) -> str:
        label, url = match.groups()
        if not url.startswith(("http://", "https://")):
            return label
        # The text is already escaped, so undo that for the URL before link() redoes it.
        url = url.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        return keep(link(url, label.replace("*", "")))

    def convert_heading(match: re.Match) -> str:
        return _BOLD + match.group(1).replace("**", "") + _BOLD

    substitutions: list[tuple[str, str | Callable[[re.Match], str], int]] = [
        (r"```[^\n`]*\n(.*?)```", lambda m: keep(f"```\n{m.group(1)}```"), re.DOTALL),
        (r"(?:^[ \t]*\|.*(?:\n|$))+", lambda m: keep(f"```\n{m.group().rstrip()}\n```\n"), re.M),
        (r"`[^`\n]+`", lambda m: keep(m.group()), 0),
        (r"\[([^\]\n]+)\]\(([^)\s]+)\)", convert_link, 0),
        (r"^#{1,6}[ \t]+(.+?)[ \t]*#*$", convert_heading, re.M),
        (r"^([ \t]*)[*+-][ \t]+", r"\1• ", re.M),
        (r"\*\*(.+?)\*\*", rf"{_BOLD}\1{_BOLD}", 0),
        (r"(?<!\w)__(.+?)__(?!\w)", rf"{_BOLD}\1{_BOLD}", 0),
        (r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])", r"_\1_", 0),
        (r"~~(.+?)~~", r"~\1~", 0),
    ]
    text = escape(re.sub(r"[\x00\x01]", "", text))
    for pattern, replacement, flags in substitutions:
        text = re.sub(pattern, replacement, text, flags=flags)
    text = text.replace(_BOLD, "*")

    # Newest first, because a kept link's label can contain kept inline code.
    for index in range(len(kept) - 1, -1, -1):
        text = text.replace(f"\x00{index}\x00", kept[index])
    return text


def format_sources(sources: list[dict]) -> str:
    """Render service.ask sources as numbered links with their classification.

    The numbers match the [N] citations in the answer.
    """
    lines = []
    for source in sources:
        name = source["filename"]
        if source["heading"]:
            name += f" — {source['heading']}"
        label = escape(name)
        if source["source_url"]:
            label = link(source["source_url"], label)
        lines.append(f"[{source['index']}] {label} ({source['classification']})")
    return "\n".join(["*Sources*", *lines]) if lines else ""


def format_answer(result: dict) -> str:
    """Render a service.ask result as one mrkdwn string: the answer, then its sources."""
    parts = [to_mrkdwn(result["answer"]).strip(), format_sources(result["sources"])]
    return "\n\n".join(part for part in parts if part)


def split_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Split text into pieces of at most limit characters, at line breaks where possible."""
    pieces = []
    while len(text) > limit:
        cut = text.rfind("\n", 1, limit + 1)
        if cut == -1:
            cut = limit
        pieces.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*pieces, text] if text or not pieces else pieces
