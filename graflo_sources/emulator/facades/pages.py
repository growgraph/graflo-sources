"""The emulator's HTML pages: one shell shared by the chat and tracker façades.

A page is a sidebar (the workspace, the signed-in reader, their conversations or
projects) beside a main pane (a header and the content). Every value on a page
comes from the world; the pages carry no product's logo, colours or name.

Avatars draw their initials from ``data-i`` in CSS, so a page's text holds a
person's name once, beside the avatar, and never the initials.
"""

from __future__ import annotations

import html
from datetime import datetime
from typing import NamedTuple

from ..world import World

ACCENT = "#0F766E"
#: Eight avatar colours, far enough apart to tell people apart at a glance.
AVATAR_COLOURS = (
    "#2E7D6B",
    "#4F5FB8",
    "#B5573C",
    "#8A5CA8",
    "#2F78A8",
    "#9A6F1E",
    "#557F2E",
    "#B04A72",
)

LOCK = (
    '<svg class="lock" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">'
    '<path fill="currentColor" d="M4 7V5a4 4 0 1 1 8 0v2h1v8H3V7zm2 0h4V5a2 2 0 1 0-4 '
    '0z"/></svg>'
)


class NavItem(NamedTuple):
    """One sidebar link: its path, its label, whether it is the page shown, and
    an optional note after it (``private``, a count)."""

    href: str
    label: str
    current: bool = False
    note: str = ""
    locked: bool = False


def initials(name: str) -> str:
    """The first letters of a name's first and last words, upper-cased."""
    words = [w for w in name.split() if w[:1].isalnum()]
    if not words:
        return "?"
    first, last = words[0][0], words[-1][0] if len(words) > 1 else ""
    return (first + last).upper()


def avatar(world: World, key: str, *, small: bool = False) -> str:
    """A square of the person's initials; its colour follows their place among the
    world's people, so the first eight people never share one."""
    index = next(i for i, p in enumerate(world.people) if p.key == key)
    colour = AVATAR_COLOURS[index % len(AVATAR_COLOURS)]
    size = " sm" if small else ""
    letters = html.escape(initials(world.person(key).name))
    return (
        f'<span class="av{size}" data-i="{letters}" '
        f'style="background:{colour}" aria-hidden="true"></span>'
    )


def person(world: World, key: str) -> str:
    """A person by name, with a small avatar."""
    return (
        f'<span class="person">{avatar(world, key, small=True)}'
        f"{html.escape(world.person(key).name)}</span>"
    )


def clock(at: datetime) -> str:
    """*at* as a ``<time>``: hours and minutes shown, the full instant in its attribute."""
    return f'<time datetime="{at.isoformat()}">{at.strftime("%H:%M")}</time>'


def day(at: datetime) -> str:
    """The day of *at*, as a divider labels it."""
    return f"{at.strftime('%A')}, {at.day} {at.strftime('%B %Y')}"


def stamp(at: datetime) -> str:
    """*at* as a ``<time>`` with its date: ``2 December 2026, 09:14``."""
    return (
        f'<time datetime="{at.isoformat()}">'
        f"{at.day} {at.strftime('%B %Y, %H:%M')}</time>"
    )


def nav(sections: list[tuple[str, list[NavItem]]]) -> str:
    """The sidebar's link lists, one titled list per section; empty sections are left out."""
    parts: list[str] = []
    for title, items in sections:
        if not items:
            continue
        links = "".join(
            f'<li><a href="{html.escape(i.href)}"'
            f"{' aria-current="page"' if i.current else ''}>"
            f"{LOCK if i.locked else ''}<span>{html.escape(i.label)}</span>"
            f"{f'<small>{html.escape(i.note)}</small>' if i.note else ''}</a></li>"
            for i in items
        )
        parts.append(f"<h2>{html.escape(title)}</h2><ul>{links}</ul>")
    return "".join(parts)


def shell(
    title: str,
    *,
    look: str,
    world: World,
    reader: str | None,
    sidebar: str,
    header: str,
    content: str,
    footer: str = "",
) -> str:
    """A whole page: the sidebar beside the header and content.

    Args:
        title: The document title.
        look: ``chat`` (a dark sidebar) or ``tracker`` (a light one).
        world: The world the page shows.
        reader: The signed-in person's key; ``None`` for an app.
        sidebar: The sidebar's lists, from :func:`nav`.
        header: The main pane's header.
        content: The main pane's content.
        footer: Pinned under the content (a chat's message box).
    """
    me = f'<p class="me">{person(world, reader) if reader else "an app"}</p>'
    return document(
        title,
        f'<div class="app {look}"><nav class="side" aria-label="Workspace">'
        f'<p class="ws">{html.escape(world.installation.name)}</p>{me}{sidebar}</nav>'
        f'<main><header class="top">{header}</header>'
        f'<div class="content">{content}</div>{footer}</main></div>',
    )


def document(title: str, body: str) -> str:
    """An HTML document with the shared style."""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )


def plain(title: str, text: str) -> str:
    """A page with one line of text and no shell: an error answer."""
    return document(title, f'<p class="plain">{html.escape(text)}</p>')


STYLE = (
    "*{box-sizing:border-box}"
    "body{margin:0;font:15px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;"
    "color:#1f2328;background:#fff}"
    "a{color:" + ACCENT + "}"
    "p{margin:.2rem 0}"
    ".plain{margin:2rem}"
    ".app{display:grid;grid-template-columns:15.5rem minmax(0,1fr);min-height:100vh}"
    ".side{padding:.9rem .6rem;font-size:14px}"
    ".chat .side{background:#262b33;color:#c9ced6}"
    ".tracker .side{background:#f4f5f7;color:#3b4350;border-right:1px solid #e1e4e8}"
    ".ws{font-weight:700;font-size:17px;margin:0;padding:.1rem .6rem}"
    ".chat .ws{color:#fff}"
    ".me{display:flex;gap:.5rem;align-items:center;padding:.3rem .6rem .6rem;"
    "font-size:13px;margin:0}"
    ".side h2{font-size:12px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;"
    "margin:1rem .6rem .3rem;color:#8b929c}"
    ".side ul{list-style:none;margin:0;padding:0}"
    ".side a{display:flex;gap:.4rem;align-items:center;padding:.2rem .6rem;"
    "border-radius:6px;color:inherit;text-decoration:none}"
    ".chat .side a:hover{background:#323844}"
    ".tracker .side a:hover{background:#e7e9ed}"
    ".side a[aria-current=page]{background:" + ACCENT + ";color:#fff}"
    ".side small{margin-left:auto;opacity:.7}"
    "main{display:flex;flex-direction:column;min-height:100vh;min-width:0}"
    ".top{border-bottom:1px solid #e1e4e8;padding:.8rem 1.75rem}"
    ".top h1{font-size:19px;margin:0;line-height:1.3}"
    ".where,.crumbs{color:#656d76;font-size:13px;margin:0}"
    ".crumbs a{color:inherit}"
    ".content{flex:1;padding:.6rem 1.75rem 2rem;max-width:62rem}"
    ".av{flex:none;display:inline-flex;align-items:center;justify-content:center;"
    "width:36px;height:36px;border-radius:8px;"
    "color:#fff;font-size:14px;font-weight:600}"
    ".av.sm{width:22px;height:22px;border-radius:5px;font-size:10px}"
    ".av::before{content:attr(data-i)}"
    ".lock{flex:none;vertical-align:-1px}"
    # chat
    "ol.msgs,ol.replies{list-style:none;margin:0;padding:0}"
    ".msg{display:grid;grid-template-columns:36px minmax(0,1fr);gap:0 .7rem;"
    "padding:.45rem .6rem;border-radius:6px}"
    ".msg.target{background:#e7f3f1;box-shadow:inset 3px 0 " + ACCENT + "}"
    ".msg.system{color:#656d76;font-style:italic}"
    ".msg .who b{font-weight:700}"
    ".msg time{color:#656d76;font-size:12px;margin-left:.4rem}"
    ".msg .who a{color:inherit;text-decoration:none}"
    ".msg .who a:hover time{text-decoration:underline}"
    ".msg p{white-space:pre-wrap}"
    ".msg .edited{color:#656d76;font-size:12px}"
    ".n{color:" + ACCENT + ";font-size:13px;font-weight:600;margin:.25rem 0 0}"
    "ol.replies{margin:.3rem 0 0;padding-left:.7rem;border-left:2px solid #e1e4e8}"
    "ol.replies .msg{grid-template-columns:22px minmax(0,1fr);padding:.3rem .5rem}"
    "ol.replies .av{width:22px;height:22px;border-radius:5px;font-size:10px}"
    ".day{display:flex;align-items:center;gap:.7rem;color:#656d76;font-size:12px;"
    "font-weight:600;margin:.8rem 0 .2rem}"
    ".day::before,.day::after{content:'';flex:1;border-top:1px solid #e1e4e8}"
    ".box{margin:0 1.75rem 1.2rem;max-width:58.5rem;border:1px solid #c9ced6;"
    "border-radius:8px;padding:.6rem .8rem;color:#8b929c}"
    # tracker
    "table{border-collapse:collapse;width:100%;margin-top:.6rem}"
    "th,td{text-align:left;padding:.45rem .6rem;border-bottom:1px solid #e1e4e8;"
    "vertical-align:middle}"
    "th{color:#656d76;font-weight:600;font-size:13px}"
    "td:not(:nth-child(2)){white-space:nowrap}"
    ".person{display:inline-flex;gap:.45rem;align-items:center}"
    ".none{color:#8b929c}"
    ".st{display:inline-block;font-size:12px;font-weight:700;text-transform:uppercase;"
    "letter-spacing:.03em;padding:.05rem .4rem;border-radius:4px;"
    "background:#e7e9ed;color:#3b4350}"
    ".st.indeterminate{background:#dbe7f5;color:#1f4f82}"
    ".st.done{background:#dcefe0;color:#1d6b34}"
    ".issue{display:grid;grid-template-columns:minmax(0,1fr) 16rem;gap:2rem}"
    ".issue h2{font-size:15px;margin:1.2rem 0 .4rem}"
    ".fields{margin:1rem 0 0;padding:.8rem 1rem;border:1px solid #e1e4e8;"
    "border-radius:8px;font-size:14px}"
    ".fields dt{color:#656d76;font-size:12px;font-weight:600;margin-top:.6rem}"
    ".fields dt:first-child{margin-top:0}"
    ".fields dd{margin:.1rem 0 0}"
    ".description h1,.description h2,.description h3,.description h4{font-size:16px;"
    "margin:.9rem 0 .2rem}"
    "ol.comments{list-style:none;margin:0;padding:0}"
    ".cmt{display:grid;grid-template-columns:36px minmax(0,1fr);gap:0 .7rem;"
    "padding:.6rem;border-radius:6px;margin:.3rem 0}"
    ".cmt:target{background:#e7f3f1;box-shadow:inset 3px 0 " + ACCENT + "}"
    ".cmt time{color:#656d76;font-size:12px;margin-left:.4rem}"
    ".cmt.restricted{background:#f6f7f9;border:1px dashed #c9ced6}"
    ".restricted-to{display:inline-flex;gap:.3rem;align-items:center;margin-left:.5rem;"
    "font-size:12px;font-weight:600;color:#7a4b00;background:#fdf1d8;border-radius:4px;"
    "padding:0 .4rem}"
)
