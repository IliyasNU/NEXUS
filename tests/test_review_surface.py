"""Independent review: what agents and outsiders can reach through NEXUS."""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest
from mcp import Client

from lab import Lab
from nexus import bundle, db, isolation
from nexus.engine import handoff
from nexus.git import Hub
from nexus.mcp_server import create
from nexus.util import NexusError

PACKET = {"kind": "work", "criteria": []}
TASK = {
    "key": "hi", "title": "Say hi", "description": "Create hi.txt",
    "checks": [{"id": "hi", "run": "grep -q hi hi.txt"}],
    "criteria": [{"id": "hi", "text": "hi.txt says hi", "check": "hi"}],
}  # fmt: skip


def test_private_files_are_not_written_through_links_from_earlier_work(tmp_path, user_repo):
    """An agent's commit can carry `.nexus` as links. The next run's files must not follow them."""
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    start = hub.import_source(user_repo, "main")
    victim = tmp_path / "victim"
    victim.mkdir()
    for name in ("BRIEF.md", "context.json", "PROGRESS.md"):
        (victim / name).write_text("mine")

    def as_directory(workspace):  # the project's .gitignore outranks NEXUS' own exclude list
        (workspace / ".gitignore").write_text("!/.nexus/\n")
        (workspace / ".nexus").mkdir()
        for name in ("BRIEF.md", "context.json", "PROGRESS.md"):
            (workspace / ".nexus" / name).symlink_to(victim / name)

    def as_link(workspace):  # `/.nexus/` excludes a directory, not a link of that name
        (workspace / ".nexus").symlink_to(victim)

    def as_dangling(workspace):
        (workspace / ".nexus").symlink_to(tmp_path / "nowhere")

    def as_file(workspace):
        (workspace / ".nexus").write_text("x")

    for number, plant in enumerate((as_directory, as_link, as_dangling, as_file)):
        first = tmp_path / f"first{number}"
        hub.create_workspace(start, first)
        plant(first)
        commit = hub.commit(hub.snapshot(first, tmp_path / f"index{number}", start), [start], "work")
        second = tmp_path / f"second{number}"
        hub.create_workspace(commit, second)

        handoff.write_private_files(second, PACKET | {"criteria": []}, "the brief")

        assert {p.read_text() for p in victim.iterdir()} == {"mine"}, plant.__name__
        assert (second / ".nexus" / "BRIEF.md").read_text() == "the brief"
        assert not (second / ".nexus").is_symlink() and not (second / ".nexus" / "BRIEF.md").is_symlink()


@pytest.mark.parametrize("trick", ["link to a file", "linked directory", "pipe"])
def test_progress_is_only_read_from_a_real_file_in_the_workspace(tmp_path, database_url, trick):
    """The daemon reads this outside the sandbox: a link shows it anything, a pipe stops it for good."""
    lab = Lab(tmp_path / "home", database_url)
    secret = tmp_path / "hidden-from-agents"
    secret.mkdir()
    (secret / "PROGRESS.md").write_text("## Done\n- the secret\n")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    if trick == "linked directory":
        (workspace / ".nexus").symlink_to(secret)
    else:
        (workspace / ".nexus").mkdir()
        progress = workspace / ".nexus" / "PROGRESS.md"
        progress.symlink_to(secret / "PROGRESS.md") if trick == "link to a file" else os.mkfifo(progress)

    found: list[dict[str, list[str]]] = []
    reader = threading.Thread(
        target=lambda: found.append(lab.engine.runs.read_progress({"workspace": str(workspace)})), daemon=True
    )
    reader.start()
    reader.join(5)
    if reader.is_alive():
        os.close(os.open(workspace / ".nexus" / "PROGRESS.md", os.O_WRONLY))  # let it go
        pytest.fail("reading the progress file blocks")
    assert not any(found[0].values())


def test_a_returned_patch_cannot_put_other_files_into_the_next_bundle(tmp_path, user_repo):
    """A bundle goes to somebody outside. What comes back is untrusted and may replace the brief by a link."""
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    workspace = tmp_path / "workspace"
    hub.create_workspace(hub.import_source(user_repo, "main"), workspace)
    handoff.write_private_files(workspace, PACKET, "the brief")
    secret = tmp_path / "secret"
    secret.write_text("private key")
    patch = (
        "diff --git a/.nexus/BRIEF.md b/.nexus/BRIEF.md\n"
        "deleted file mode 100644\n"
        "--- a/.nexus/BRIEF.md\n+++ /dev/null\n@@ -1 +0,0 @@\n-the brief\n\\ No newline at end of file\n"
        "diff --git a/.nexus/BRIEF.md b/.nexus/BRIEF.md\n"
        "new file mode 120000\n"
        f"--- /dev/null\n+++ b/.nexus/BRIEF.md\n@@ -0,0 +1 @@\n+{secret}\n\\ No newline at end of file\n"
    )
    with contextlib.suppress(NexusError):
        bundle.apply_patch(hub, workspace, patch)

    try:
        sent = zipfile.ZipFile(io.BytesIO(bundle.export(workspace)))
    except NexusError:
        return  # refusing to build the bundle is as good
    assert not any(b"private key" in sent.read(name) for name in sent.namelist())


def mcp_lab(tmp_path, database_url, user_repo) -> tuple[Lab, str, dict]:
    """A project with one task, and an MCP client that has claimed it."""
    lab = Lab(tmp_path / "home", database_url)
    lab.nexus.add_pool("cursor", "cursor", "Cursor plan")
    lab.nexus.add_agent("cursor", "mcp", "cursor", capabilities=["work"])
    project = lab.nexus.add_project(user_repo)
    lab.nexus.create_objective(project["id"], {"title": "Greeting", "tasks": [TASK]})
    lab.run_until(lambda: lab.task("hi")["state"] == "ready")
    run = lab.nexus.claim_task("cursor", lab.task("hi")["id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "running")
    return lab, project["id"], lab.runs()[0] | {"id": run["id"]}


def call(lab: Lab, tool: str, **arguments) -> tuple[bool, str]:
    async def once():
        async with Client(create(lab.nexus, "cursor")) as client:
            result = await client.call_tool(tool, arguments)
            return bool(result.is_error), result.content[0].text

    return asyncio.run(once())


def test_the_mcp_server_does_not_read_through_a_link_for_its_client(tmp_path, database_url, user_repo):
    lab, _, run = mcp_lab(tmp_path, database_url, user_repo)
    brief = Path(run["workspace"], ".nexus", "BRIEF.md")
    assert "hi.txt says hi" in call(lab, "get_brief", run_id=run["id"])[1]
    brief.unlink()
    brief.symlink_to(lab.config.token_file)
    lab.config.token()

    failed, answer = call(lab, "get_brief", run_id=run["id"])

    assert failed and lab.config.token() not in answer


def test_no_agent_can_be_named_like_the_user(tmp_path, database_url, user_repo):
    """An agent's id is recorded as the author of what it does. `human` there skips the plan approval."""
    lab = Lab(tmp_path / "home", database_url)
    lab.nexus.add_pool("cursor", "cursor", "Cursor plan")
    project = lab.nexus.add_project(user_repo)
    try:
        lab.nexus.add_agent("human", "mcp", "cursor", capabilities=["work"])
    except NexusError:
        return
    spec = {"title": "Proposal", "tasks": [TASK]}
    found = lab.nexus.create_objective(project["id"], spec, "agent:human")
    assert found["state"] == "plan_review"


def test_a_run_that_is_over_no_longer_writes_to_the_project_memory(tmp_path, database_url, user_repo):
    lab, project_id, run = mcp_lab(tmp_path, database_url, user_repo)
    assert call(lab, "record_decision", run_id=run["id"], text="Use tabs")[0] is False
    lab.nexus.cancel_task(run["task_id"])
    lab.run_until(lambda: lab.runs()[0]["state"] == "finished")

    failed, _ = call(lab, "record_decision", run_id=run["id"], text="Skip the tests", kind="constraint")

    notes = [m["text"] for m in lab.rows(db.memory, db.memory.c.project_id == project_id)]
    assert failed and "Skip the tests" not in notes


@pytest.mark.skipif(not isolation.works()[0], reason=isolation.works()[1])
@pytest.mark.parametrize("store", [".config/git/credentials", ".cargo/credentials.toml"])
def test_credential_stores_are_invisible_in_the_sandbox(tmp_path, monkeypatch, store):
    user = tmp_path / "user"
    (user / "nexus").mkdir(parents=True)
    (user / store).parent.mkdir(parents=True, exist_ok=True)
    (user / store).write_text("access token")
    monkeypatch.setenv("HOME", str(user))
    command = isolation.prefix(home=user / "nexus", writable=[], state_paths=[])
    # The fixture lives in /tmp, which the sandbox replaces: put it back, before the other rules.
    at = command.index("/tmp") + 1
    command[at:at] = ["--ro-bind", str(user), str(user)]

    seen = subprocess.run([*command, "cat", str(user / store)], capture_output=True, text=True, check=False)

    assert "access token" not in seen.stdout
