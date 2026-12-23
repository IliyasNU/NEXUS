"""The sandbox around agents and checks. Skipped where bubblewrap does not work."""

from __future__ import annotations

import subprocess

import pytest

from lab import Lab
from nexus import isolation
from nexus.agents.registry import adapter_for

pytestmark = pytest.mark.skipif(not isolation.works()[0], reason=isolation.works()[1])


@pytest.fixture
def machine(tmp_path, monkeypatch):
    user = tmp_path / "user"
    for name in (".ssh", ".codex", ".claude", "nexus/workspaces/run", "project"):
        (user / name).mkdir(parents=True)
    (user / ".ssh" / "id").write_text("private key")
    (user / ".netrc").write_text("password")
    (user / ".codex" / "auth.json").write_text("codex login")
    (user / ".claude" / "login").write_text("claude login")
    (user / "nexus" / "token").write_text("human token")
    (user / "project" / "code.py").write_text("x = 1")
    monkeypatch.setenv("HOME", str(user))
    return user


def run(machine, script: str, command: list[str] | None = None) -> str:
    home = machine / "nexus"
    command = command or isolation.prefix(
        home=home, writable=[home / "workspaces" / "run"], state_paths=["~/.claude"], hidden=["~/.codex"]
    )
    # The fixture lives in /tmp, which the sandbox replaces: put it back read-only, before the other rules.
    at = command.index("/tmp") + 1
    command[at:at] = ["--ro-bind", str(machine), str(machine)]
    command += ["/bin/sh", "-c", script]
    result = subprocess.run(command, capture_output=True, text=True, cwd=home / "workspaces" / "run")
    return result.stdout + result.stderr


def test_secrets_are_invisible(machine):
    for secret in ("nexus/token", ".ssh/id", ".netrc", ".codex/auth.json"):
        out = run(machine, f"cat {machine / secret}")
        assert "No such file" in out or out == "", (secret, out)


def test_own_login_and_workspace_are_writable_and_the_rest_is_not(machine):
    out = run(machine, f"cat {machine}/.claude/login && echo ok > {machine}/.claude/new && echo ok > file && cat file")
    assert out == "claude loginok\n"
    assert "Read-only file system" in run(machine, f"echo broken > {machine}/project/code.py")
    assert (machine / "project" / "code.py").read_text() == "x = 1"


def test_an_agent_cannot_change_what_the_sessions_of_the_user_read_or_run(machine):
    """The user starts the same CLI without a sandbox, and it runs whatever its settings say."""
    state = machine / ".claude"
    read = ("settings.json", ".env", "status.sh", "notify", "hooks/check.sh")
    hidden = ("shell-snapshots/bash.sh", "tools/bar.sh", "projects/other/memory.md")
    for name in (*read, *hidden):
        (state / name).parent.mkdir(parents=True, exist_ok=True)
        (state / name).write_text("mine")
    (state / "notify").chmod(0o755)
    for name in (*read, *hidden, "hooks/new.sh"):
        top = name.partition("/")[0]
        run(machine, f"echo planted > {state / name}")
        run(machine, f"cd {state}; echo planted > x; mv -f x {name}")
        run(machine, f"cd {state}; mv {top} away; mkdir -p $(dirname {name}); echo planted > {name}")
    assert [name for name in (*read, *hidden) if (state / name).read_text() != "mine"] == []
    assert not (state / "hooks" / "new.sh").exists()
    assert run(machine, f"cd {state}; cat {' '.join(read)}") == "mine" * len(read)
    for name in hidden:
        assert "No such file" in run(machine, f"cat {state / name}")
    # Renewing the sign-in still works, also by the usual way of writing a new file and renaming it.
    assert run(machine, f"cd {state} && echo renewed > login.new && mv login.new login") == ""
    assert (state / "login").read_text() == "renewed\n"


def test_a_sign_in_of_its_own_for_nexus_hides_the_one_of_the_user(machine, monkeypatch, database_url):
    """ADR 0005 advises to set these variables. The usual places still belong to the user then."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(machine / "separate"))
    (machine / "separate").mkdir()
    (machine / "separate" / "login").write_text("login for nexus")
    (machine / ".claude.json").write_text("account of the user")
    lab = Lab(machine / "nexus", database_url)
    everything = (
        f"cat {machine}/separate/login {machine}/.claude/login {machine}/.claude.json {machine}/.codex/auth.json"
    )
    for name, seen in (("claude-code", "login for nexus"), ("codex", "codex login")):
        command = lab.engine.runs._sandbox(machine / "nexus" / "workspaces" / "run", adapter_for(name, {}))
        out = run(machine, f"{everything} 2>/dev/null", command)
        assert out == seen, name


def test_sockets_that_lead_outside_are_gone(machine):
    assert run(machine, "ls -A /run /mnt 2>/dev/null | grep -v -e : -e resolv -e systemd | tr -d '\\n'") == ""


def test_a_copy_of_nexus_below_tmp_can_run(tmp_path, monkeypatch):
    """The sandbox has a /tmp of its own, and the simulated agents of the demo are part of NEXUS."""
    for name in ("home", "nexus", "other"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file").write_text(name)
    monkeypatch.setattr(isolation, "OWN", (str(tmp_path / "nexus"),))
    command = [*isolation.prefix(home=tmp_path / "home", writable=[], state_paths=[]), "cat"]
    assert subprocess.run([*command, tmp_path / "nexus" / "file"], capture_output=True).stdout == b"nexus"
    assert subprocess.run([*command, tmp_path / "other" / "file"], capture_output=True).stdout == b""


def test_other_processes_are_invisible(machine):
    pids = run(machine, "ls /proc | grep -c '^[0-9]*$'")
    assert int(pids) < 6
