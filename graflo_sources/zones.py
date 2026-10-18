"""Access zone keys: the canonical names of the zones a unit is visible in.

A base zone key is ``gf-zone/1|<provider>|<installation>|<container kind>|<immutable id>``;
a composite zone key names the ids of the zones it requires. A zone's integer
id is computed from its key by a function the caller passes in.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

ZONE_KEY_VERSION = "gf-zone/1"

ZoneId = Callable[[str], int]


def base_zone_key(
    provider: str, installation: str, kind: str, container_id: str
) -> str:
    """The canonical key of a base access zone.

    ``gf-zone/1|<provider>|<installation>|<container kind>|<immutable id>``.

    Raises:
        ValueError: A part is empty or contains ``|``.
    """
    parts = [provider, installation, kind, container_id]
    for part in parts:
        if not part or "|" in part:
            raise ValueError(f"invalid zone key part: {part!r}")
    return "|".join([ZONE_KEY_VERSION, *parts])


def composite_zone_key(base_keys: Iterable[str], zone_id: ZoneId) -> str:
    """The canonical key of the zone that requires every zone in *base_keys*.

    ``gf-zone/1|and|<id>,<id>,...`` over the required zone ids, deduplicated
    and sorted ascending. *zone_id* maps a key to its id.
    """
    ids = sorted({zone_id(key) for key in base_keys})
    return f"{ZONE_KEY_VERSION}|and|{','.join(str(i) for i in ids)}"
