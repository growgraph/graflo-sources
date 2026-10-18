"""``graflo-sources-emulator``: serve the emulator."""

from __future__ import annotations

from pathlib import Path

import click


@click.command()
@click.option(
    "--world",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="World file; the packaged fixture world by default.",
)
@click.option(
    "--world-name",
    default=None,
    help="A packaged world by name (larkspur, support).",
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8790, show_default=True, type=int)
def main(world: Path | None, world_name: str | None, host: str, port: int) -> None:
    """Serve the provider emulator over one fixture world."""
    import uvicorn

    from .app import create_app
    from .world import load_world

    uvicorn.run(
        create_app(load_world(world, name=world_name)),
        host=host,
        port=port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
