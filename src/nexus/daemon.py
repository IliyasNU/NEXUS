"""The long-running process: engine, health checks and API."""

from __future__ import annotations

import errno
import logging
import signal
import socket
import threading
from collections.abc import Callable
from pathlib import Path
from types import FrameType

import uvicorn
from sqlalchemy.exc import SQLAlchemyError

from . import db, isolation
from .agents.registry import adapter_for
from .engine.engine import AlreadyRunning, Engine, daemon_running
from .service import Nexus
from .util import NexusError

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
        for thread in self._threads:
            if thread.ident is not None:
                thread.join(30.0 if thread.name == "engine" else 5.0)

    def _work(self) -> None:
        try:
            self.engine.run_forever(self.stopping)
        except BaseException as error:  # above all: another daemon is running
            self.failure = error
            self.stopping.set()

    def _probe(self) -> None:
        """Notice agents that were signed out, updated or repaired. Costs no quota."""
        while not self.stopping.is_set():
            agents = []
            try:
                with self.nexus.store.read() as tx:
                    agents = tx.find(db.agents, db.agents.c.enabled)
            except SQLAlchemyError:  # such as a database that is restarting
                log.exception("no health checks this time")
            for agent in agents:
                if self.stopping.is_set():
                    return
                if adapter_for(agent["adapter"]).capabilities.automated:
                    try:
                        self.nexus.probe_agent(agent["id"])
                    except Exception:
                        log.exception("probing %s failed", agent["id"])
            self.stopping.wait(PROBE_INTERVAL)


class Server(uvicorn.Server):
    """Tells the open event streams about Ctrl+C. Uvicorn itself would wait for them and then break them off."""

    def __init__(self, config: uvicorn.Config, stopping: threading.Event) -> None:
        super().__init__(config)
        self.stopping = stopping

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        self.force_exit = self.should_exit  # asked for the second time
        self.should_exit = True
        self.stopping.set()


def serve(nexus: Nexus, host: str, port: int, ready: Callable[[], None]) -> None:
    """Run until interrupted. `ready` is called as soon as a browser can connect."""
    from .api.app import create_app

    isolation.enabled(nexus.config.isolation)  # refuses if the user insists on a sandbox that does not work
    if daemon_running(nexus.config.home):
        raise AlreadyRunning("NEXUS is already running with {home}", home=nexus.config.home)
    daemon = Daemon(nexus)
    app = create_app(nexus, {host} if host not in ("0.0.0.0", "::") else set(), dashboard(), daemon.stopping)
    server = Server(uvicorn.Config(app, log_config=None, timeout_graceful_shutdown=2), daemon.stopping)

    def watch() -> None:
        daemon.stopping.wait()
        server.should_exit = True

    with _listen(host, port, nexus.config.home / "nexus.toml") as listening:
        daemon.start()
        threading.Thread(target=watch, daemon=True).start()
        ready()
        try:
            server.run([listening])
        finally:
            daemon.stop()
    if daemon.failure:
        raise daemon.failure


def _listen(host: str, port: int, settings: Path) -> socket.socket:
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        return socket.create_server((host, port), family=family, backlog=128)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            other = "Port {port} is in use by something else or by another NEXUS. Write another one into {file}"
            raise NexusError(other, port=port, file=settings) from error
        raise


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
