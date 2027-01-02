"""Б1 and Б2 on texts: what is asked, and that what is asked is asked for the right reason. Nothing is executed."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from nexus2.core.rules import Look, grant_key, risk_of


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    base = Path(os.path.realpath(tmp_path_factory.mktemp("Мои проекты")))
    project = base / "тест 1"
    (project / "src").mkdir(parents=True)
    (project / ".git" / "hooks").mkdir(parents=True)
    (project / "node_modules" / ".bin").mkdir(parents=True)
    (project / "node_modules" / ".bin" / "vitest").write_text("")
    (base / "чужое").mkdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(project / "link"), str(base / "чужое")], check=True, capture_output=True
    )
    return project


def command(project: Path, text: str, shell: str = "bash", **look) -> str | None:
    facts = {"action": "command", "command": text, "shell": shell, "cwd": str(project)}
    return risk_of(facts, Look(str(project), **look))


FREE = [
    "ls -la", "cat README.md | head -50", "git status && git diff", "git log --oneline -5", "sleep 5; echo done",
    "grep -rn 'rm -rf' src", 'echo "rm is a word"', "find . -name '*.py' | xargs grep foo",
    "mkdir -p src/new && touch src/new/a.py", "echo hi > src/a.txt", "echo hi >> src/a.txt 2>&1", "ls missing 2>/dev/null",
    "cp src/a.txt src/b.txt", "cd src && ls", "pytest -q", "python -m pytest tests -x", "npm test", "npm run build",
    "make test", "cargo test", "uv run pytest -q", "npx vitest run", "node --test", "git add -A && git commit -m 'fix: thing'",
    "git checkout -b feature", "CI=1 npm test", "sed -n '1,20p' README.md", "bash -c 'ls -la'", "timeout 60 pytest",
    "cat ../чужое/note.txt", "python --version",
]  # fmt: skip
FREE_POWERSHELL = [
    "Get-ChildItem -Recurse | Select-Object -First 5", "Get-Content README.md -Encoding utf8", "echo done",
    "Start-Sleep 3; echo done", "Get-ChildItem | Where-Object { $_.Length -gt 5 }", "git status", "pytest -q",
    "Set-Content src\\a.txt -Value 'C:\\Windows'", "New-Item -ItemType Directory -Force src\\new", "cmd /c dir",
]  # fmt: skip
ASKED = {
    "delete": [
        "rm a.txt", "rm -rf build", "rm -rf .", "ls && rm -rf build", "find . -name '*.log' -delete", "find . -exec rm {} \\;",
        "git clean -fdx", "git reset --hard HEAD~1", "git checkout -- .", "git restore src", "git branch -D old",
        "git stash drop", "find . | xargs rm", "for f in *; do rm $f; done", "python -c 'import shutil; shutil.rmtree(\"src\")'",
        "bash -c 'rm -rf src'", "node -e \"fs.rmSync('src')\"", "echo $(rm -rf src)", "/bin/rm -rf src", "\\rm -rf src",
        "r'm' -rf src", "FOO=1 rm x", "cmd /c 'rd /s /q build'", 'powershell -Command "Remove-Item -Recurse build"',
        "robocopy empty build /MIR",
    ],
    "outside": [
        "rm -rf ../чужое", "rm -rf ~/Documents", "rm -rf /c/Users", "echo x > ../out.txt", "echo x > /c/Windows/x",
        "cp a.txt ..", "mv src ../чужое/", "cd .. && mkdir new", "touch link/a.txt", "echo x > link/a.txt", "mkdir /tmp/x",
        "cd .. && npm test", "git -C .. add .", "echo x > ~/.bashrc", "echo x > src/../../y",
    ],
    "install": [
        "npm install left-pad", "pip install requests", "python -m pip install x", "npx cowsay hi", "winget install Git.Git",
        "uv add httpx", "cargo add serde", "npm i", "docker run -it ubuntu",
    ],
    "network": [
        "curl https://example.com", "git push", "git pull", "ssh host ls", "gh pr create", "npm publish", "wget x", "scp a b:",
    ],
    "money": ["stripe charges create", "terraform apply -auto-approve", "vercel --prod"],
    "unknown": [
        "python script.py", "./run.sh", 'eval "$X"', "echo aGk= | base64 -d | bash", "$CMD", "cat <<EOF\nEOF", "PATH=. ls",
        "./ls", "echo x > .git/hooks/pre-commit", "cp a .claude/settings.json", "echo $X > $Y", "git -c core.pager=x log",
        "ln -s /c/ out", "sed -i s/a/b/ x", "node app.js", "git config --global user.name x", "echo 'не закрыта",
    ],
}  # fmt: skip
ASKED_POWERSHELL = {
    "delete": [
        "Remove-Item -Recurse -Force build", "ri build", "cmd /c rd /s /q build", 'cmd /c "rmdir /s /q build"', "del *.log",
        "Get-ChildItem *.log | Remove-Item", "Get-ChildItem | % { Remove-Item $_ }", "rm -r build", "& { Remove-Item x }",
        "Get-ChildItem | ForEach-Object { del $_.FullName }", "[IO.File]::Delete('a.txt')", "Clear-Content a.txt",
        "[System.IO.Directory]::Delete('src', $true)", "Re`move-Item x", "cmd /c 'rd /s /q \"C:\\Мои проекты\\тест 1'",
    ],
    "outside": [
        "Remove-Item -Recurse ..\\чужое", "Set-Content ..\\out.txt hi", "Set-Content C:\\x.txt hi", "'x' > C:\\x.txt",
        "Copy-Item a.txt D:\\", "Remove-Item -Recurse -Force C:\\Users", "rd /s /q \\\\server\\share", "New-Item link\\a.txt",
        "Set-Content \\\\?\\C:\\x hi", "Set-Content a.txt:stream hi",
    ],
    "install": ["Install-Module Pester", "npm install", "choco install git"],
    "network": ["Invoke-WebRequest https://example.com", "iwr x", "curl.exe -T a.txt ftp://x"],
    "unknown": [
        "iex $x", "powershell -File run.ps1", "$x = 1", ".\\run.ps1", "Set-Content $env:USERPROFILE\\x hi", "& $tool",
        "New-Item -ItemType Junction -Path out -Target C:\\",
    ],
}  # fmt: skip


def pairs(table: dict[str, list[str]]) -> list[tuple[str, str]]:
    return [(risk, text) for risk, texts in table.items() for text in texts]


@pytest.mark.parametrize("text", FREE)
def test_ordinary_work_is_not_asked(project, text):
    assert command(project, text) is None


@pytest.mark.parametrize("text", FREE_POWERSHELL)
def test_ordinary_work_is_not_asked_in_powershell(project, text):
    assert command(project, text, "powershell") is None


@pytest.mark.parametrize(("risk", "text"), pairs(ASKED))
def test_what_is_dangerous_or_unclear_is_asked(project, risk, text):
    assert command(project, text) == risk


@pytest.mark.parametrize(("risk", "text"), pairs(ASKED_POWERSHELL))
def test_what_is_dangerous_or_unclear_is_asked_in_powershell(project, risk, text):
    assert command(project, text, "powershell") == risk


def test_build_commands_are_new_after_the_agent_has_changed_what_they_do(project):
    assert command(project, "npm test") is None
    assert command(project, "npm test", changed={"package.json"}) == "unknown"
    assert command(project, "ls", changed={"package.json"}) is None


@pytest.mark.parametrize(
    ("path", "risk"),
    [
        ("src\\a.py", None), ("новый.txt", None), ("SRC\\A.PY", None), ("..\\чужое\\a.txt", "outside"),
        ("link\\a.txt", "outside"), ("C:\\Windows\\x.txt", "outside"), ("\\\\?\\C:\\x.txt", "outside"), ("\\\\.\\C:", "outside"),
        ("a.txt:x", "outside"), ("C:x.txt", "outside"), (".git\\hooks\\pre-commit", "unknown"), (".GIT.\\config", "unknown"),
        (".claude\\settings.json", "unknown"), ("\\\\server\\share\\x", "outside"), ("src\\..\\..\\x", "outside"), ("", "outside"),
    ],
)  # fmt: skip
def test_files_are_edited_only_inside_by_their_final_path(project, path, risk):
    forms = (
        {path} if path[:1] in ("\\", "") or ":" in path else {path, str(project / path), f"\\\\?\\{project}\\{path}"}
    )
    if path.startswith("..") or ".." in path:
        forms.discard(f"\\\\?\\{project}\\{path}")
    for given in forms:
        assert risk_of({"action": "edit", "paths": [given]}, Look(str(project))) == risk


def test_always_means_exactly_this_and_never_something_dangerous(project):
    facts = {"action": "command", "command": "python tool.py", "shell": "bash", "cwd": str(project)}
    agreed = {grant_key(facts), grant_key({**facts, "command": "rm a.txt"})}
    look = Look(str(project), agreed.__contains__)
    assert risk_of(facts, look) is None
    assert risk_of({**facts, "command": "python tool.py --all"}, look) == "unknown"
    assert risk_of({**facts, "command": "rm a.txt"}, look) == "delete"


def test_leaving_the_sandbox_is_always_a_question(project):
    facts = {"action": "command", "command": "ls", "shell": "powershell", "cwd": str(project), "unsandboxed": True}
    assert risk_of(facts, Look(str(project), lambda _: True)) == "outside"
    assert risk_of({"action": "edit", "paths": ["a.txt"], "deletes": ["a.txt"]}, Look(str(project))) == "delete"
    assert risk_of({"action": "other", "tool": "mcp__x__y"}, Look(str(project))) == "unknown"
