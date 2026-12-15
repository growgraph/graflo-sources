"""Generate the API reference tree at build time.

Writes one ``mkdocstrings`` page per public module of ``graflo_sources`` into
the virtual docs directory that ``mkdocs-gen-files`` feeds into the build;
``literate-nav`` builds the sidebar from that directory. Private modules
(``_*.py``) and package ``__init__`` files are skipped.

These pages are not written to disk and must not be committed: the plugin
opens each path in ``"w"`` mode, so a committed file at a generated path is
replaced before anything renders.
"""

from pathlib import Path

import mkdocs_gen_files

PACKAGE = "graflo_sources"
REFERENCE = Path("reference", "python")

for path in sorted(Path(PACKAGE).rglob("*.py")):
    rel = path.relative_to(PACKAGE)
    if any(part.startswith("_") for part in rel.parts):
        continue
    parts = list(rel.with_suffix("").parts)
    doc_path = rel.with_suffix(".md")
    # A page named index.md would be its directory's landing page.
    if doc_path.name == "index.md":
        doc_path = doc_path.with_name("index_module.md")

    with mkdocs_gen_files.open(REFERENCE / doc_path, "w") as f:
        ident = ".".join([PACKAGE, *parts])
        f.write(f'---\ntitle: "{parts[-1]}"\n---\n\n# `{ident}`\n\n::: {ident}\n')

    # Edit paths resolve against the docs directory; the module lives above it.
    mkdocs_gen_files.set_edit_path(REFERENCE / doc_path, Path("..", path))
