"""The sandbox around agents and checks. Skipped where bubblewrap does not work."""

from __future__ import annotations

import subprocess

import pytest

from nexus import isolation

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


def run(machine, script: str) -> str:
    home = machine / "nexus"
    command = isolation.prefix(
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


def test_an_agent_cannot_change_the_settings_of_its_cli(machine):
    """The user starts the same CLI without a sandbox, and it runs whatever its settings say."""
    state = machine / ".claude"
    for name in ("settings.json", "hooks/check.sh", "notify.sh", "cli/config.toml", "projects/other/memory.md"):
        (state / name).parent.mkdir(parents=True, exist_ok=True)
        (state / name).write_text("mine")
    (state / "notify.sh").chmod(0o755)
    for name in ("settings.json", "hooks/check.sh", "hooks/new.sh", "notify.sh", "cli/config.toml"):
        assert "Read-only file system" in run(machine, f"echo planted > {state / name}"), name
        assert "planted" not in run(machine, f"cd {state}; echo planted > x; mv x {name}; cat {name}"), name
    assert "No such file" in run(machine, f"cat {state}/projects/other/memory.md")
    assert (state / "projects" / "other" / "memory.md").read_text() == "mine"
    # Renewing the sign-in still works, also by the usual way of writing a new file and renaming it.
    assert run(machine, f"cd {state} && echo renewed > login.new && mv login.new login") == ""
    assert (state / "login").read_text() == "renewed\n"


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
