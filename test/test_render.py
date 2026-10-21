"""HTML and Markdown to plain text, and the cut into sections."""

from __future__ import annotations

from graflo_sources.render import (
    Block,
    html_blocks,
    markdown_blocks,
    plain_blocks,
    render,
    sections,
    slug,
)


def test_html_block_elements_become_paragraphs_and_br_a_line() -> None:
    text = render(
        "<p>The pump <b>stops</b>\n after   ten minutes.</p><div>Line one<br>line two</div>"
        "<ul><li>first</li><li>second</li></ul>",
        "html",
    )
    assert text == (
        "The pump stops after ten minutes.\n\nLine one\nline two\n\nfirst\n\nsecond"
    )


def test_html_drops_script_and_style_and_unescapes_entities() -> None:
    text = render(
        "<style>p{color:red}</style><p>Fish &amp; chips &lt;3 &#8211; caf&eacute;</p>"
        "<script>alert(1)</script>",
        "html",
    )
    assert text == "Fish & chips <3 – café"


def test_html_headings_keep_their_text_as_heading_blocks() -> None:
    found = html_blocks("<h1>Symptom</h1><p>Stops.</p><h3>Next</h3><p>Check.</p>")
    assert found == [
        Block(text="Symptom", heading=1),
        Block(text="Stops."),
        Block(text="Next", heading=3),
        Block(text="Check."),
    ]


def test_html_pre_keeps_its_whitespace() -> None:
    assert render("<pre>a  b\n  c</pre><p>d</p>", "html") == "a  b\n  c\n\nd"


def test_markdown_loses_heading_markers_emphasis_and_link_syntax() -> None:
    found = markdown_blocks(
        "# Symptom #\n\nThe **P-200** stops after _ten_ minutes; see "
        "[the log](https://example.com/log) and ![a photo](p.png).\n\n"
        "Site\n====\n\n`firmware 3.0` is *installed*, ~~3.1~~ is not. \\*literal\\*"
    )
    assert found == [
        Block(text="Symptom", heading=1),
        Block(text="The P-200 stops after ten minutes; see the log and a photo."),
        Block(text="Site", heading=1),
        Block(text="firmware 3.0 is installed, 3.1 is not. *literal*"),
    ]


def test_markdown_code_fences_are_kept_as_text() -> None:
    found = markdown_blocks("Run:\n\n```sh\nflash --version **3.0.2**\n```\n\nDone.")
    assert [b.text for b in found] == ["Run:", "flash --version **3.0.2**", "Done."]


def test_plain_text_paragraphs_are_blank_line_runs() -> None:
    assert [b.text for b in plain_blocks("one\ntwo\n\n \n three\n")] == [
        "one\ntwo",
        " three",
    ]


BODY = [
    Block(text="Preamble."),
    Block(text="Symptom", heading=1),
    Block(text="It stops."),
    Block(text="Next", heading=2),
    Block(text="a" * 30),
    Block(text="b" * 30),
    Block(text="c" * 80),
]


def test_sections_start_at_headings_named_by_their_heading() -> None:
    assert sections(BODY, headings=True) == [
        ("_top", "Preamble."),
        ("symptom", "Symptom\n\nIt stops."),
        ("next", "\n\n".join(["Next", "a" * 30, "b" * 30, "c" * 80])),
    ]


def test_max_chars_cuts_a_long_section_between_paragraphs() -> None:
    assert sections(BODY, headings=True, max_chars=70) == [
        ("_top", "Preamble."),
        ("symptom", "Symptom\n\nIt stops."),
        ("next", "\n\n".join(["Next", "a" * 30, "b" * 30])),
        ("next.2", "c" * 80),  # longer than max_chars, but one paragraph: kept whole
    ]


def test_max_chars_without_headings_cuts_the_whole_text() -> None:
    two = BODY[4:6]
    assert sections(two, headings=False, max_chars=62) == [
        ("_top", "a" * 30 + "\n\n" + "b" * 30)
    ]
    assert sections(two, headings=False, max_chars=61) == [
        ("_top", "a" * 30),
        ("_top.2", "b" * 30),
    ]


def test_anchors_survive_a_section_inserted_above_and_repeat_by_occurrence() -> None:
    def anchors(markdown: str) -> list[str]:
        return [a for a, _ in sections(markdown_blocks(markdown), headings=True)]

    before = anchors("# Symptom\nStops.\n\n# Next\nCheck.")
    after = anchors("# Site\nBerlin.\n\n# Symptom\nStops.\n\n# Next\nCheck.")
    assert before == ["symptom", "next"] and after == ["site", "symptom", "next"]
    assert anchors("# Note\na\n\n# Note\nb\n\n## Note 2\nc") == [
        "note",
        "note~2",
        "note-2",
    ]
    assert slug("Étape 1: vérifier!") == "étape-1-vérifier"
    assert slug("***") == "section"


def test_an_unclosed_head_does_not_drop_the_body() -> None:
    page = "<html><head><title>T</title><body><p>Body text.</p></body></html>"
    assert render(page, "html") == "Body text."
    assert render("<head><meta charset=utf-8><p>Kept.</p>", "html") == "Kept."


def test_an_unclosed_heading_ends_at_the_next_block() -> None:
    assert html_blocks("<h2>Symptom<p>It stops.</p><p>Again.</p>") == [
        Block(text="Symptom", heading=2),
        Block(text="It stops."),
        Block(text="Again."),
    ]


def test_raw_html_in_markdown_is_reduced_to_text() -> None:
    text = render(
        "Before <b>bold</b> &amp; after.\n\n<script>\nalert(1)\n\nmore()\n</script>\n\n"
        "<style>p{}</style>Shown <!-- hidden -->here.\n\nSee <https://example.com/a>.",
        "markdown",
    )
    assert text == "Before bold & after.\n\nShown here.\n\nSee https://example.com/a."
    assert "alert" not in text and "more()" not in text


def test_control_characters_and_placeholder_code_points_cannot_break_rendering() -> (
    None
):
    assert render("a\x00b \ue0000\ue001 `c`", "markdown") == "ab 0 c"
    assert render("<p>x\x00y</p>", "html") == "xy"


def test_fences_open_and_close_on_bare_fence_lines_only() -> None:
    inline = markdown_blocks("Run ```ls``` now.")
    assert [b.text for b in inline] == ["Run ls now."]
    found = markdown_blocks(
        "```\nline ``` inside\n```not a close\n> quoted\n```\nAfter."
    )
    assert [b.text for b in found] == [
        "line ``` inside\n```not a close\n> quoted",
        "After.",
    ]
    quoted = markdown_blocks("> ```\n> > code\n> ```")
    assert [b.text for b in quoted] == ["> code"]


def test_dunder_names_and_links_with_parentheses_survive() -> None:
    assert (
        render("Call __init__ and **bold**.", "markdown") == "Call __init__ and bold."
    )
    assert (
        render(
            'See [Foo](https://en.wikipedia.org/wiki/Foo_(bar)) and ![x](a.png "t").',
            "markdown",
        )
        == "See Foo and x."
    )
