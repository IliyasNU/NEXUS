"""What only a real Windows can show. The job `wsl` of CI runs it in WSL2. Elsewhere it is skipped."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from lab import Lab
from nexus import background
from nexus.git import linux_path
from nexus.util import new_id
from test_manage import accepted, writer

pytestmark = pytest.mark.skipif(
    not (background.on_wsl() and Path("/mnt/c").is_dir()), reason="needs Windows and its drive C"
)


def windows(*command: str) -> str:
    return subprocess.run(command, cwd="/mnt/c", capture_output=True, text=True, check=True).stdout.strip()


def test_a_project_on_the_drive_of_windows(tmp_path, database_url):
    """Made by Git for Windows, and named the way the Explorer copies it. The result is a branch that Windows sees."""
    folder = windows("cmd.exe", "/c", "echo %TEMP%") + "\\" + new_id("tst")
    repo = rf"{folder}\my app"
    windows("git.exe", "init", "-q", "-b", "main", repo)
    windows("git.exe", "-C", repo, "config", "user.name", "Dana User")
    windows("git.exe", "-C", repo, "config", "user.email", "dana@example.com")
    windows("git.exe", "-C", repo, "commit", "-q", "--allow-empty", "-m", "first")
    lab = Lab(tmp_path / "home", database_url)
    writer(lab, "writer", "one")
    try:
        branch = accepted(lab, lab.nexus.add_project(f'"{repo}"'), "one")["published_branch"]
        assert windows("git.exe", "-C", repo, "show", f"{branch}:one.txt") == "x"
        assert windows("git.exe", "-C", repo, "status", "--porcelain") == ""
    finally:
        shutil.rmtree(linux_path(folder))
