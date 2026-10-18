"""Dot paths into records, JSON pointers, and ``{path}`` templates."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

_MISSING = object()
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


def get_path(obj: Any, path: str, default: Any = None) -> Any:
    """Return the value at dot path *path* in *obj*, or *default*.

    A segment that is an integer indexes a list.
    """
    current = obj
    for segment in path.split("."):
        if isinstance(current, Mapping):
            current = current.get(segment, _MISSING)
        elif isinstance(current, Sequence) and not isinstance(current, str):
            try:
                current = current[int(segment)]
            except (ValueError, IndexError):
                current = _MISSING
        else:
            current = _MISSING
        if current is _MISSING:
            return default
    return current


def lookup(path: str, *scopes: Any) -> Any:
    """Return the value of *path* in the first scope that has one, else ``None``."""
    for scope in scopes:
        value = get_path(scope, path)
        if value is not None:
            return value
    return None


def pointer(*segments: str | int) -> str:
    """Build an RFC 6901 JSON pointer from *segments*."""
    escaped = (str(s).replace("~", "~0").replace("/", "~1") for s in segments)
    return "".join("/" + s for s in escaped)


def path_pointer(path: str) -> str:
    """The JSON pointer that addresses dot path *path*."""
    return pointer(*path.split("."))


def resolve_pointer(doc: Any, ptr: str) -> Any:
    """Return the value *ptr* addresses in *doc*.

    Raises:
        KeyError: The pointer does not resolve.
    """
    if ptr == "":
        return doc
    if not ptr.startswith("/"):
        raise KeyError(f"not a JSON pointer: {ptr!r}")
    current = doc
    for raw in ptr[1:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(current, Mapping) and token in current:
            current = current[token]
        elif (
            isinstance(current, list) and token.isdigit() and int(token) < len(current)
        ):
            current = current[int(token)]
        else:
            raise KeyError(f"pointer {ptr!r} does not resolve")
    return current


#: Filters a placeholder may name after ``|``: ``{ts|digits}``.
TEMPLATE_FILTERS: dict[str, Callable[[str], str]] = {
    "digits": lambda value: "".join(c for c in value if c.isdigit()),
}


def render_template(template: str, *scopes: Any) -> str:
    """Fill each ``{path}`` or ``{path|filter}`` in *template* from the first scope that has it.

    Raises:
        KeyError: A placeholder resolves in no scope, or names an unknown filter.
    """

    def fill(match: re.Match[str]) -> str:
        path, _, name = match.group(1).partition("|")
        value = lookup(path, *scopes)
        if value is None:
            raise KeyError(f"template field {path!r} is not set")
        if not name:
            return str(value)
        if name not in TEMPLATE_FILTERS:
            raise KeyError(f"unknown template filter {name!r}")
        return TEMPLATE_FILTERS[name](str(value))

    return _PLACEHOLDER.sub(fill, template)


def template_filters(template: str) -> set[str]:
    """The filters *template* names."""
    return {
        found.partition("|")[2]
        for found in _PLACEHOLDER.findall(template)
        if "|" in found
    }
