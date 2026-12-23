"""Independent review: what agents and outsiders can reach through NEXUS."""

from __future__ import annotations

from nexus.engine import handoff
from nexus.git import Hub

PACKET = {"kind": "work", "criteria": []}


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
