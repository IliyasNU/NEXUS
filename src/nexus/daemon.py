"""The long-running process: engine, health checks and API."""

from __future__ import annotations

import logging
import signal
import threading
from pathlib import Path

import uvicorn

from . import db
from .agents.registry import adapter_for
from .engine.engine import Engine
from .service import Nexus

log = logging.getLogger("nexus.daemon")

PROBE_INTERVAL = 300.0


def dashboard() -> Path | None:
    """The built dashboard, inside an installed package or next to the source code."""
    here = Path(__file__).parent
    return next((p for p in (here / "static", here.parents[1] / "web" / "out") if (p / "index.html").exists()), None)


class Daemon:
    """The engine and the health checks, each in a thread of its own."""

    def __init__(self, nexus: Nexus) -> None:
        self.nexus = nexus
        self.engine = Engine(nexus)
        self.stopping = threading.Event()
        self.failure: BaseException | None = None
        self._threads = [
            threading.Thread(target=self._work, name="engine", daemon=True),
            threading.Thread(target=self._probe, name="probe", daemon=True),
        ]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        """Running agents are not touched. The next start picks them up again."""
        self.stopping.set()
        self.engine.wake.set()
        self._threads[0].join(30)

    def _work(self) -> None:
        try:
            self.engine.run_forever(self.stopping)
        except BaseException as error:  # above all: another daemon is running
            self.failure = error
            self.stopping.set()

    def _probe(self) -> None:
        """Notice agents that were signed out, updated or repaired. Costs no quota."""
        while not self.stopping.is_set():
            with self.nexus.store.read() as tx:
                agents = tx.find(db.agents, db.agents.c.enabled)
            for agent in agents:
                if self.stopping.is_set():
                    return
                if adapter_for(agent["adapter"]).capabilities.automated:
                    try:
                        self.nexus.probe_agent(agent["id"])
                    except Exception:
                        log.exception("probing %s failed", agent["id"])
            self.stopping.wait(PROBE_INTERVAL)


def serve(nexus: Nexus, host: str, port: int) -> None:
    """Run until interrupted."""
    from .api.app import create_app

    daemon = Daemon(nexus)
    app = create_app(nexus, {host} if host not in ("0.0.0.0", "::") else set(), dashboard())
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=2))

    def watch() -> None:
        daemon.stopping.wait()
        server.should_exit = True

    daemon.start()
    threading.Thread(target=watch, daemon=True).start()
    try:
        server.run()
    finally:
        daemon.stop()
    if daemon.failure:
        raise daemon.failure


def run_engine_only(nexus: Nexus) -> None:
    """Without API, for the demonstration and for tests that kill it."""
    daemon = Daemon(nexus)
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: daemon.stopping.set())
    daemon.start()
    while not daemon.stopping.wait(1):
        pass
    daemon.stop()
    if daemon.failure:
        raise daemon.failure
