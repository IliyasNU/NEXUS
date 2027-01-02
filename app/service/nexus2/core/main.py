"""`nexus2-service`: start the service, or hand over the keys of the one that is running."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import socket
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import cast

import uvicorn

from .. import __version__
from ..adapters.programs import billing_keys, forget_temporary
from .api import Service, build
from .keys import AGENT_ASKS, KeyPipe, ask
from .security import Gate
from .store import Store
from .types import AGENTS, Adapters, Steer
from .util import AppError

log = logging.getLogger("nexus2")
DAY = 86_400


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nexus2-service")
    parser.add_argument("--parent-window", action="store_true", help="started by the window, which reads one JSON line")
    parser.add_argument("--data", type=Path, help="instead of %%LOCALAPPDATA%%\\NEXUS2")
    parser.add_argument("--web", type=Path, default=Path(sys.executable).parent / "web", help="the built window")
    parser.add_argument("--fake", action="store_true", help="agents from a script instead of real ones")
    parser.add_argument("--fake-steer", choices=("native", "after_turn", "none"), help="how the script takes a message")
    parser.add_argument("--idle-exit", type=float, default=600, help="seconds without a window and without work")
    parser.add_argument("--programs", type=Path, help="for tests: a JSON file with programs in place of the real ones")
    parser.add_argument("--version", action="version", version=__version__)
    options = parser.parse_args(argv)
    try:
        return _run(options)
    except AppError as error:
        _say(json.dumps(error.body()).encode() + b"\n")
    except Exception as error:
        log.exception("the service could not start")
        _say(json.dumps(AppError(500, "start_failed", f"Служба не запустилась: {error}").body()).encode() + b"\n")
    return 3


def _run(options: argparse.Namespace) -> int:
    from .jobs import belongs_to_agent

    if belongs_to_agent(os.getpid()):  # it would know the keys of a service that it starts itself
        raise AGENT_ASKS
    data = (options.data or Path(os.environ["LOCALAPPDATA"], "NEXUS2")).absolute()
    data.mkdir(parents=True, exist_ok=True)
    data = Path(os.path.realpath(data))
    for _ in range(50):
        if pipe := KeyPipe.claim(data):
            break
        if line := ask(data):
            _say(line)
            return 0 if b'"error"' not in line else 3
    else:
        raise AppError(500, "service_unreachable", "Служба NEXUS запущена, но не отвечает.")
    _log_to(data / "service.log")
    asyncio.run(
        _serve(
            data, pipe, _adapters(options.fake, options.fake_steer, options.programs), options.web, options.idle_exit
        )
    )
    return 0


def _adapters(fake: bool, steer: Steer | None, programs: Path | None) -> Adapters:
    if fake:
        from .fake import FakeAdapters

        return FakeAdapters(dict.fromkeys(AGENTS, steer) if steer else None)
    from .. import adapters

    if programs:
        adapters.programs.use(programs)
    return cast(Adapters, adapters)


async def _serve(data: Path, pipe: KeyPipe, adapters: Adapters, web: Path, idle_exit: float) -> None:
    (data / "runs").mkdir(exist_ok=True)
    key, user_key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # nobody can listen on the same port
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    service = Service(Store(data / "nexus2.db"), adapters, data, user_key)
    gate = Gate(build(service, web), port, key)
    server = uvicorn.Server(
        uvicorn.Config(
            gate, log_config=None, access_log=False, lifespan="off", server_header=False, ws="none",
            timeout_graceful_shutdown=3,
        )
    )  # fmt: skip
    service.commands.purge(service.runs)
    forget_temporary()
    await service.check_agents()
    service.commands.warn_about_keys(billing_keys())
    service.engine.start()
    line = json.dumps({"port": port, "key": key, "user_key": user_key, "version": __version__}).encode() + b"\n"
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started and not serving.done():
        await asyncio.sleep(0.01)
    service.engine.in_background(service.read_limits())
    service.engine.in_background(service.engine.forget_snapshots(service.commands))
    daily = asyncio.create_task(_daily(service))
    idle = asyncio.create_task(_leave_when_idle(service, server, idle_exit))
    pipe.open(line)
    _say(line)
    try:
        await serving
    finally:
        daily.cancel()
        idle.cancel()
        service.hub.close()
        await service.engine.close()
        service.store.close()


async def _leave_when_idle(service: Service, server: uvicorn.Server, patience: float) -> None:
    """Without a window and without work there is no reason to stay. The next window starts the service again."""
    quiet = 0.0
    while quiet < patience:
        await asyncio.sleep(min(5.0, patience))
        quiet = 0.0 if service.hub.queues or service.engine.busy() else quiet + min(5.0, patience)
    log.info("nobody is here and nothing is left to do")
    server.should_exit = True


async def _daily(service: Service) -> None:
    while True:
        await asyncio.sleep(DAY)
        service.commands.purge(service.runs)
        await service.engine.forget_snapshots(service.commands)


def _say(line: bytes) -> None:
    """The one line for the window. A window that is gone already is no reason to fail."""
    try:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    except (OSError, AttributeError):
        pass


def _log_to(path: Path) -> None:
    handler = RotatingFileHandler(path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


if __name__ == "__main__":
    sys.exit(main())
