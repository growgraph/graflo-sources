# Reference

The [Python API](python/lander.md) has one page per module, generated from the
docstrings. Import the submodules; the package itself exports only
`__version__`.

| Module | Holds |
|---|---|
| [`lander`](python/lander.md) | `land`, `read_record`, `read_landed`, `landed_document`, `landed_documents`: read a kit's connectors into the lake |
| [`index`](python/index_module.md) | The run index on GraFlo's lake index: `index_manifest`, `open_run`, `list_runs`, `since_last`, `landed_records`, `read_records`, `IndexRun` |
| [`records`](python/records.md) | `build_source_records`, `place_texts`, `TextUnit`, `record_containers` |
| [`episodes`](python/episodes.md) | `build_episodes`, `Episode`, `read_text`, `read_texts` |
| [`texts`](python/texts.md) | `TextsConfig`, `load_texts`: the `texts.yaml` model |
| [`render`](python/render.md) | `render`, `sections`, `slug`: plain text and sections from HTML and Markdown |
| [`documents`](python/documents.md) | `read_document`, `DocumentError` |
| [`upload`](python/upload.md) | `land_document`, `DocumentLanding` |
| [`kit`](python/kit.md) | `Kit`, `load_kit`, `check_kit`, `shipped_kits`, `resolve_kit`, `KitSummary`, `kits_root` |
| [`paths`](python/paths.md) | Dot paths, JSON pointers, `{path}` templates |
| [`cli`](python/cli.md) | The `graflo-sources` command |
| [`emulator`](python/emulator/app.md) | `create_app`, `load_world`, the façades and the pytest plugin |

## The command line

```bash title="Every command"
graflo-sources kits
graflo-sources check --kit KIT
graflo-sources land --kit KIT --base-url URL --token-env VAR --lake LAKE \
    --installation ID [--since last | --since MARK | --since CONNECTOR=MARK ...] \
    [--resume RUN] [--manifest KEY] [--resource NAME ...]
graflo-sources runs --kit KIT --lake LAKE --installation ID
graflo-sources records --kit KIT --lake LAKE --installation ID (--run RUN ... | --all) \
    [--base-url URL] [--out FILE]
graflo-sources episodes --lake LAKE --records FILE [--context-window N] [--out FILE]
graflo-sources-emulator --world PATH [--host HOST] [--port PORT]
```

`KIT` is a shipped kit's name or a kit directory. `graflo-sources <command> --help` lists
every option.
