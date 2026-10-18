"""Run the emulator for tests: in process, or as a live server on a free port."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict

from .state import Emulator


class LiveEmulator(BaseModel):
    """A running emulator.

    Attributes:
        base_url: Its root URL, ``http://127.0.0.1:<port>``.
        app: The app it serves.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    base_url: str
    app: FastAPI

    @property
    def emulator(self) -> Emulator:
        """The state behind the app."""
        return self.app.state.emulator


@contextmanager
def live_emulator(
    app: FastAPI, *, startup_timeout_s: float = 10.0
) -> Generator[LiveEmulator]:
    """Serve *app* with uvicorn on a free local port, in a background thread.

    Raises:
        RuntimeError: The server did not start in time.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    deadline = time.monotonic() + startup_timeout_s
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            server.should_exit = True
            raise RuntimeError("emulator did not start")
        time.sleep(0.01)
    try:
        yield LiveEmulator(base_url=f"http://127.0.0.1:{port}", app=app)
    finally:
        server.should_exit = True
        thread.join(timeout=startup_timeout_s)
        sock.close()
