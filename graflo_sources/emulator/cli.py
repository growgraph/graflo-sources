"""``graflo-sources-emulator``: serve the emulator."""

from __future__ import annotations

from pathlib import Path

import click


@click.command()
@click.option(
    "--world",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="The world file to serve.",
)
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8790, show_default=True, type=int)
def main(world: Path, host: str, port: int) -> None:
    """Serve the provider emulator over one world file."""
    import uvicorn

    from .app import create_app
    from .world import load_world

    uvicorn.run(
        create_app(load_world(world)),
        host=host,
        port=port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
