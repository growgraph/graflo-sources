"""graflo-sources: land provider records, emit SourceRecord records and episodes.

Import the submodules: :mod:`graflo_sources.lander`, :mod:`graflo_sources.records`,
:mod:`graflo_sources.episodes`, :mod:`graflo_sources.documents`,
:mod:`graflo_sources.index`, :mod:`graflo_sources.kit`.
The emulator is :mod:`graflo_sources.emulator` (``emulator`` extra).
"""

from importlib.metadata import version

__version__ = version("graflo-sources")
