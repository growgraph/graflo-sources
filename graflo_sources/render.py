"""Plain text from a unit's HTML or Markdown, and its cut into sections.

A body renders to blocks: paragraphs, headings and code, in document order.
Plain text is the blocks joined by a blank line. :func:`sections` cuts the
blocks at headings and, past ``max_chars``, at paragraph boundaries, and names
each section by its heading.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Literal

from pydantic import BaseModel, ConfigDict

Format = Literal["plain", "markdown", "html"]

# Control characters other than tab and newline, and the private-use code
# points the Markdown renderer uses as placeholders: never part of a text.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f\ue000\ue001]")


class Block(BaseModel):
    """One paragraph, heading or code block of rendered text.

    Attributes:
        text: Its plain text.
        heading: Its level (1-6) when it is a heading.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    heading: int | None = None


def join(blocks: list[Block]) -> str:
    """The blocks as plain text, a blank line between each."""
    return "\n\n".join(b.text for b in blocks)


# --- plain ---------------------------------------------------------------------

_BLANK = re.compile(r"\n(?:[ \t]*\n)+")


def plain_blocks(text: str) -> list[Block]:
    """Paragraphs of plain text: runs of lines between blank lines."""
    return [Block(text=p.strip("\n")) for p in _BLANK.split(text) if p.strip()]


# --- HTML ------------------------------------------------------------------------

_BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "body",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "footer",
    "form",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "pre",
    "section",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "tr",
    "ul",
}
_HEADINGS = {f"h{n}": n for n in range(1, 7)}
_DROPPED = {"script", "style", "template", "title", "noscript"}
_SPACE = re.compile(r"[ \t\r\n\f\v]+")


class _HtmlBlocks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._lines: list[str] = [""]
        self._heading: int | None = None
        self._pre = 0
        self._dropped = 0

    def _flush(self) -> None:
        lines = [line.strip() for line in self._lines] if not self._pre else self._lines
        text = "\n".join(lines).strip("\n")
        if text.strip():
            self.blocks.append(Block(text=text, heading=self._heading))
        self._lines = [""]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            self._dropped = 0  # an unclosed element of the head ends here
        if tag in _DROPPED:
            self._dropped += 1
        elif tag in _HEADINGS:
            self._flush()
            self._heading = _HEADINGS[tag]
        elif tag in _BLOCK_TAGS:
            self._flush()
            self._heading = None  # an unclosed heading ends at the next block
            if tag == "pre":
                self._pre += 1
        elif tag == "br":
            self._lines.append("")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._lines.append("")
        elif tag in _BLOCK_TAGS:
            self._flush()
            self._heading = None

    def handle_endtag(self, tag: str) -> None:
        if tag in _DROPPED:
            self._dropped = max(0, self._dropped - 1)
        elif tag in _HEADINGS:
            self._flush()
            self._heading = None
        elif tag in _BLOCK_TAGS:
            self._flush()
            if tag == "pre":
                self._pre = max(0, self._pre - 1)

    def handle_data(self, data: str) -> None:
        if self._dropped:
            return
        if self._pre:
            first, *rest = data.split("\n")
            self._lines[-1] += first
            self._lines.extend(rest)
            return
        text = _SPACE.sub(" ", data)
        if not self._lines[-1] or self._lines[-1].endswith(" "):
            text = text.lstrip(" ")
        self._lines[-1] += text

    def close(self) -> None:
        super().close()
        self._flush()


def html_blocks(text: str) -> list[Block]:
    """Blocks of an HTML body: block elements end a block, ``<br>`` a line.

    Script, style and title content is dropped and entities are unescaped;
    heading text is kept, as a heading block, until the heading closes or the
    next block element starts.
    """
    parser = _HtmlBlocks()
    parser.feed(_UNSAFE.sub("", text))
    parser.close()
    return parser.blocks


# --- Markdown ----------------------------------------------------------------------

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_QUOTE = re.compile(r"^ {0,3}> ?")
_PARENS = r"\((?:[^()\s]|\([^()\s]*\))*(?:\s+(?:\"[^\"]*\"|'[^']*'))?\)"
_IMAGE = re.compile(r"!\[([^\]]*)\]" + _PARENS)
_LINK = re.compile(r"\[([^\]]+)\](?:" + _PARENS + r"|\[[^\]]*\])")
_AUTOLINK = re.compile(r"<((?:https?|mailto):[^>\s]+)>")
_CODE = re.compile(r"(`+)(.+?)\1")
_DUNDER = re.compile(r"(?<![\w*])__[A-Za-z0-9]\w*?__(?![\w*])")
_STRONG = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_EM_STAR = re.compile(r"\*(?=\S)(.+?)(?<=\S)\*")
_EM_UNDER = re.compile(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~>|<])")
_TAG = re.compile(r"</?[A-Za-z][^>]*>|<!--|&[#A-Za-z0-9]+;")
_RAW_DROPPED = re.compile(
    r"<(script|style|template|noscript)\b[^>]*>.*?(?:</\1\s*>|$)|<!--.*?(?:-->|$)",
    re.IGNORECASE | re.DOTALL,
)
_KEPT = re.compile("\ue000(\\d+)\ue001")


def _html_inline(text: str) -> str:
    """Raw HTML in a Markdown paragraph reduced to its text."""
    return "\n".join(b.text for b in html_blocks(text))


def _inline(text: str) -> str:
    """Markdown inline syntax reduced to its text; code spans, escaped
    characters and dunder names (``__init__``) are kept verbatim."""
    kept: list[str] = []

    def keep(value: str) -> str:
        kept.append(value)
        return f"\ue000{len(kept) - 1}\ue001"

    text = _CODE.sub(lambda m: keep(m.group(2).strip()), text)
    text = _ESCAPE.sub(lambda m: keep(m.group(1)), text)
    text = _AUTOLINK.sub(lambda m: keep(m.group(1)), text)
    text = _DUNDER.sub(lambda m: keep(m.group(0)), text)
    if _TAG.search(text):
        text = _html_inline(text)
    text = _IMAGE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _STRONG.sub(r"\2", text)
    for pattern in (_STRIKE, _EM_STAR, _EM_UNDER):
        text = pattern.sub(r"\1", text)
    return _KEPT.sub(lambda m: kept[int(m.group(1))], text)


def _opens_fence(line: str) -> tuple[str, int] | None:
    """``(fence character, length)`` when *line* opens a fenced code block.

    A backtick fence's info string cannot hold a backtick, so inline
    ```code``` on one line opens nothing.
    """
    found = _FENCE.match(line)
    if found is None:
        return None
    marker, info = found.group(1), found.group(2)
    if marker[0] == "`" and "`" in info:
        return None
    return marker[0], len(marker)


def _closes_fence(line: str, char: str, length: int) -> bool:
    """Whether *line* is a bare closing fence: the opening character, as many
    or more, and nothing else."""
    found = re.match(r"^ {0,3}(" + re.escape(char) + r"+)[ \t]*$", line)
    return found is not None and len(found.group(1)) >= length


def markdown_blocks(text: str) -> list[Block]:
    """Blocks of a Markdown body.

    ATX (``#``) and setext headings lose their markers; emphasis, code spans
    and link syntax are reduced to their text, and raw HTML to its text
    (script and style dropped); a fenced code block is kept verbatim, without
    its fences; ``>`` quote markers are dropped outside code.
    """
    blocks: list[Block] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            body = "\n".join(_inline(line.strip()) for line in paragraph).strip()
            if body:
                blocks.append(Block(text=body))
            paragraph.clear()

    lines = text.replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        raw = lines[index]
        quoted = _QUOTE.match(raw) is not None
        line = _QUOTE.sub("", raw)
        fence = _opens_fence(line)
        if fence is not None:
            flush()
            code: list[str] = []
            index += 1
            while index < len(lines):
                inner = _QUOTE.sub("", lines[index]) if quoted else lines[index]
                if _closes_fence(inner, *fence):
                    break
                code.append(inner)
                index += 1
            body = "\n".join(code).strip("\n")
            if body.strip():
                blocks.append(Block(text=body))
            index += 1
            continue
        atx = _ATX.match(line)
        if atx is not None:
            flush()
            title = _inline((atx.group(2) or "").strip())
            if title:
                blocks.append(Block(text=title, heading=len(atx.group(1))))
            index += 1
            continue
        setext = _SETEXT.match(line)
        if setext is not None and len(paragraph) == 1:
            title = _inline(paragraph[0].strip())
            paragraph.clear()
            if title:
                level = 1 if setext.group(1).startswith("=") else 2
                blocks.append(Block(text=title, heading=level))
            index += 1
            continue
        if not line.strip():
            flush()
        else:
            paragraph.append(line)
        index += 1
    flush()
    return blocks


def _drop_raw_html(text: str) -> str:
    """*text* without raw script, style and comment elements outside code fences."""
    out: list[str] = []
    prose: list[str] = []
    fence: tuple[str, int] | None = None
    quoted = False

    def flush() -> None:
        if prose:
            out.extend(_RAW_DROPPED.sub("", "\n".join(prose)).split("\n"))
            prose.clear()

    for line in text.replace("\r\n", "\n").split("\n"):
        if fence is None:
            opened = _opens_fence(_QUOTE.sub("", line))
            if opened is None:
                prose.append(line)
                continue
            flush()
            fence, quoted = opened, _QUOTE.match(line) is not None
        elif _closes_fence(_QUOTE.sub("", line) if quoted else line, *fence):
            fence = None
        out.append(line)
    flush()
    return "\n".join(out)


def blocks(text: str, fmt: Format) -> list[Block]:
    """The blocks of *text* in format *fmt*; control characters are dropped."""
    text = _UNSAFE.sub("", text)
    if fmt == "html":
        return html_blocks(text)
    if fmt == "markdown":
        return markdown_blocks(_drop_raw_html(text))
    return plain_blocks(text)


def render(text: str, fmt: Format) -> str:
    """*text* in format *fmt* as plain text."""
    return join(blocks(text, fmt))


# --- sections ------------------------------------------------------------------------

#: The anchor of the text before a body's first heading.
TOP = "_top"
_SLUG = re.compile(r"[^\w]+", re.UNICODE)


def slug(heading: str) -> str:
    """*heading* as an anchor: lower case, runs of non-word characters as ``-``."""
    return _SLUG.sub("-", heading.lower()).strip("-_") or "section"


def _cut(section: list[Block], max_chars: int) -> list[list[Block]]:
    """*section* in pieces of at most *max_chars*, cut between blocks.

    A block longer than *max_chars* is a piece of its own.
    """
    pieces: list[list[Block]] = []
    current: list[Block] = []
    size = 0
    for block in section:
        extra = len(block.text) + (2 if current else 0)
        if current and size + extra > max_chars:
            pieces.append(current)
            current, size = [], 0
            extra = len(block.text)
        current.append(block)
        size += extra
    if current:
        pieces.append(current)
    return pieces


def sections(
    body: list[Block], *, headings: bool, max_chars: int | None = None
) -> list[tuple[str, str]]:
    """``(anchor, plain text)`` of each section of *body*, in order.

    A section's anchor is its heading's :func:`slug`, with ``~<k>`` for the
    k-th section under the same slug, or :data:`TOP` for the text before the
    first heading; so a section keeps its anchor when others are added or
    removed around it (a removed one's anchor is simply no longer produced).
    A section cut by ``max_chars`` names its second and later pieces
    ``<anchor>.<n>``. A slug never holds ``~`` or ``.``, so anchors are unique.

    Args:
        body: The rendered blocks.
        headings: Start a section at every heading; the heading is its first line.
        max_chars: Cut a longer section between its blocks.
    """
    groups: list[tuple[str, list[Block]]] = []
    seen: dict[str, int] = {}
    for block in body:
        if not groups or (headings and block.heading is not None):
            base = slug(block.text) if headings and block.heading is not None else TOP
            seen[base] = seen.get(base, 0) + 1
            anchor = base if seen[base] == 1 else f"{base}~{seen[base]}"
            groups.append((anchor, []))
        groups[-1][1].append(block)
    found: list[tuple[str, str]] = []
    for anchor, group in groups:
        pieces = _cut(group, max_chars) if max_chars is not None else [group]
        for number, piece in enumerate(pieces, start=1):
            name = anchor if number == 1 else f"{anchor}.{number}"
            found.append((name, join(piece)))
    return found
