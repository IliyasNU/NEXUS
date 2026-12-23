"""What comes back from outside is untrusted input."""

from __future__ import annotations

import io
import zipfile

import pytest

from nexus import bundle
from nexus.git import Hub
from nexus.util import NexusError


@pytest.fixture
def workspace(tmp_path, user_repo):
    hub = Hub(tmp_path / "hub.git")
    hub.create()
    workspace = tmp_path / "workspace"
    hub.create_workspace(hub.import_source(user_repo, "main"), workspace)
    return workspace


def packed(files: dict[str, str], link: str | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        if link:
            info = zipfile.ZipInfo(link)
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "/etc/passwd")
    return out.getvalue()


@pytest.mark.parametrize("name", ["../evil.txt", "/etc/evil", "a/../../evil", "a\\..\\evil", "project/../../evil"])
def test_paths_that_lead_outside_are_refused(workspace, tmp_path, name):
    before = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(NexusError, match="unsafe path"):
        bundle.unpack(workspace, packed({name: "x", "fine.txt": "y"}))
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert not (workspace / "fine.txt").exists()  # nothing of such an archive is used


def test_links_are_refused_and_not_followed(workspace, tmp_path):
    with pytest.raises(NexusError, match="unsafe path"):
        bundle.unpack(workspace, packed({}, link="link"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (workspace / "lib").symlink_to(outside)
    bundle.unpack(workspace, packed({"lib/a.py": "x"}))
    assert list(outside.iterdir()) == [] and (workspace / "lib" / "a.py").read_text() == "x"


def test_private_directories_are_left_alone(workspace):
    config = (workspace / ".git" / "config").read_text()
    changed = bundle.unpack(workspace, packed({"project/.git/config": "x", "project/a.txt": "a", "BRIEF.md": "x"}))
    assert changed == ["a.txt"] and (workspace / ".git" / "config").read_text() == config


def test_garbage_and_bombs(workspace, monkeypatch):
    with pytest.raises(NexusError, match="not a zip"):
        bundle.unpack(workspace, b"nonsense")
    monkeypatch.setattr(bundle, "LIMIT", 10)
    with pytest.raises(NexusError, match="too large"):
        bundle.unpack(workspace, packed({"a.txt": "x" * 11}))


def patch_for(path: str, prefix: tuple[str, str] = ("a/", "b/")) -> str:
    return f"--- {prefix[0]}{path}\n+++ {prefix[1]}{path}\n@@ -1 +1 @@\n-# Sample\n+# Changed\n"


@pytest.mark.parametrize(
    "patch",
    [patch_for("README.md"), patch_for("project/README.md"), patch_for("README.md", ("", ""))],
    ids=["usual", "relative to the bundle", "without prefixes"],
)
def test_patches_in_the_forms_people_send(tmp_path, workspace, patch):
    assert bundle.apply_patch(Hub(tmp_path / "hub.git"), workspace, patch) == ["README.md"]
    assert (workspace / "README.md").read_text() == "# Changed\n"


def test_windows_line_ends_belong_to_the_files_or_to_the_patch(tmp_path, workspace):
    hub = Hub(tmp_path / "hub.git")
    bundle.apply_patch(hub, workspace, patch_for("README.md").replace("\n", "\r\n"))  # saved by an editor
    assert (workspace / "README.md").read_bytes() == b"# Changed\n"
    (workspace / "README.md").write_bytes(b"# Sample\r\n")
    bundle.apply_patch(hub, workspace, patch_for("README.md").replace("Sample\n", "Sample\r\n"))
    assert (workspace / "README.md").read_bytes() == b"# Changed\n"


def test_patch_cannot_leave_the_workspace(tmp_path, workspace):
    (tmp_path / "victim").write_text("# Sample\n")
    with pytest.raises(NexusError, match="does not fit"):
        bundle.apply_patch(Hub(tmp_path / "hub.git"), workspace, patch_for("../victim"))
    assert (tmp_path / "victim").read_text() == "# Sample\n"
