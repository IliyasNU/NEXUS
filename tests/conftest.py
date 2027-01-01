from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from nexus.db import Store

PG = os.environ.get("NEXUS_TEST_POSTGRES")  # e.g. postgresql://postgres@127.0.0.1:5433/postgres


@pytest.fixture
def database_url(tmp_path: Path):
    """SQLite by default. With NEXUS_TEST_POSTGRES the whole suite runs on PostgreSQL."""
    if not PG:
        yield f"sqlite:///{tmp_path / 'test.db'}"
        return
    name = f"nexus_{uuid.uuid4().hex[:12]}"
    admin = create_engine(PG.replace("postgresql://", "postgresql+psycopg://"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    yield PG.rsplit("/", 1)[0] + f"/{name}"
    with admin.connect() as connection:
        connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    admin.dispose()


@pytest.fixture
def store(database_url: str):
    store = Store(database_url)
    yield store
    store.close()


@pytest.fixture
def own_home(monkeypatch: pytest.MonkeyPatch):
    """An empty home directory for real CLIs: neither the real sign-ins nor the real settings are used."""
    home = Path.home() / ".cache" / "nexus-tests" / uuid.uuid4().hex
    (home / ".codex").mkdir(parents=True)
    (home / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Nobody listens there. Whatever goes wrong, these programs cannot reach a real service and spend a subscription.
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
        monkeypatch.setenv(name.lower(), "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    yield home
    shutil.rmtree(home)


def run_git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def user_repo(tmp_path: Path) -> Path:
    """A repository standing in for one of the user's own."""
    repo = tmp_path / "user-repo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    run_git(repo, "config", "user.name", "Dana User")
    run_git(repo, "config", "user.email", "dana@example.com")
    (repo / "README.md").write_text("# Sample\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-qm", "first")
    return repo
