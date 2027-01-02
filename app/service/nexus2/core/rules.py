"""What an agent may do without a question, and what the user is asked about (docs/nexus-2/contract.md, "What is asked").

The effect of a command cannot be known from its text. So this works the other way round: only what is understood as a
whole and is known to be harmless goes through. Everything else is a question, and the `risk` says why. The sandbox of
Codex, the final paths and the snapshot before a turn are further layers. None of this is called complete protection.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..host.paths import NOWHERE, final, inside

Facts = dict[str, Any]
ONLY_ONCE = ("delete", "outside", "install", "money")
"""No «Всегда для этого проекта» for these."""
ORDER = ("money", "delete", "outside", "install", "network", "unknown")


def words(text: str) -> frozenset[str]:
    return frozenset(text.split())


DELETE = words("rm rmdir rd del erase unlink shred srm truncate remove-item ri remove-itemproperty clear-content clc "
               "format diskpart rimraf clear-recyclebin cipher")  # fmt: skip
NETWORK = words("curl wget ssh scp sftp ftp rsync nc ncat telnet invoke-webrequest iwr invoke-restmethod irm gh hub "
                "start-bitstransfer bitsadmin certutil az aws gcloud kubectl send-mailmessage ngrok")  # fmt: skip
MONEY = words("stripe terraform pulumi vercel netlify heroku flyctl fly railway")
INSTALLERS = words(
    "winget choco scoop apt apt-get brew pacman msiexec install-module install-package pipx uvx npx bunx gem"
)
READ = words(
    "ls dir gci get-childitem cat type gc get-content head tail less more wc measure-object measure grep egrep fgrep rg "
    "findstr select-string sls find pwd gl get-location echo write-output write-host printf true false test [ stat file "
    "which where where.exe get-command gcm sort sort-object uniq cut tr diff fc cmp comm compare-object date get-date "
    "sleep start-sleep jq tree basename dirname realpath readlink test-path resolve-path split-path join-path select "
    "select-object where-object ? format-table ft format-list fl out-string out-null convertfrom-json convertto-json "
    "group-object nl tac rev column seq whoami hostname uname env printenv get-process ps du df get-item gi "
    "get-filehash sha256sum md5sum wait : exit set-strictmode"
)
CHANGE = words("mkdir md new-item ni touch cp copy copy-item cpi mv move move-item mi ren rename-item rni tee tee-object "
               "set-content sc add-content ac out-file chmod")  # fmt: skip
MOVE = words("cd chdir set-location sl pushd push-location")
TOOLS = words("pytest tox nox ruff mypy black isort flake8 pyright tsc vitest jest eslint prettier biome make mingw32-make "
              "nmake ninja msbuild mvn mvnw gradle gradlew ctest phpunit rspec")  # fmt: skip
SCRIPTS = words("test t build lint check typecheck format start dev run run-script")
BUILDS = {
    "cargo": words("build test check clippy fmt run bench doc"), "go": words("build test vet fmt run list version"),
    "dotnet": words("build test run format --version --info"), "cmake": None,
    "npm": SCRIPTS, "pnpm": SCRIPTS | TOOLS, "yarn": SCRIPTS | TOOLS, "bun": SCRIPTS, "deno": words("test lint fmt check"),
}  # fmt: skip
INSTALLS = {
    "npm": words("install i ci add update up exec x create init link rebuild"),
    "pnpm": words("install i add update up dlx create"), "yarn": words("install add up upgrade dlx create global"),
    "bun": words("install i add update x create"), "pip": words("install download uninstall"),
    "pip3": words("install download uninstall"), "uv": words("add sync pip tool remove lock python"),
    "poetry": words("add install update remove"), "conda": words("install create update"),
    "cargo": words("install add update"), "go": words("install get"), "dotnet": words("add tool workload restore"),
    "docker": words("pull run build compose"), "code": words("--install-extension"),
}  # fmt: skip
GIT_READ = words("status log diff show rev-parse ls-files ls-tree blame describe shortlog cat-file grep reflog merge-base "
                 "rev-list name-rev version --version check-ignore")  # fmt: skip
GIT_CHANGE = words("add commit mv init")
GIT_NETWORK = words("push fetch pull clone ls-remote submodule")
DEFINES = words("package.json makefile gnumakefile pyproject.toml tox.ini setup.cfg setup.py noxfile.py conftest.py "
                "pytest.ini build.gradle build.gradle.kts settings.gradle pom.xml cargo.toml build.rs cmakelists.txt "
                "vite.config.ts vite.config.js vitest.config.ts jest.config.js eslint.config.js deno.json go.mod")  # fmt: skip
"""Files that say what a build command does. Changed by the agent, the same command is a new one."""
GUARDED = (".git", ".claude", ".codex", ".vscode", ".idea", ".husky")
"""Folders inside a project from which other programs take orders, or an agent its own permissions."""
SOMEWHERE = re.compile(
    r"(?<![\w-])(rm|rmdir|rd|del|erase|unlink|rimraf|remove-item|ri|rmtree|deletefile|removedirectory|format)(?![\w-])|"
    r"\bos\.(remove|unlink)|\.unlink\(|fs\.rm|::delete|\.delete\(|-delete\b|--delete\b|/mir\b|/purge\b|reset\s+--hard|"
    r"clean\s+-\w*f", re.IGNORECASE,
)  # fmt: skip
"""Deleting, wherever in a command that is not understood. Used only to name the risk, never to let something through."""


@dataclass
class Look:
    """What a decision may know about the project."""

    root: str
    allowed: Callable[[str], bool] = lambda _: False
    """«Всегда для этого проекта» was the answer to exactly this."""
    changed: set[str] = field(default_factory=set)
    """Files that define commands and were changed by an agent since the user has last agreed."""


def risk_of(facts: Facts, look: Look) -> str | None:
    """None: go ahead without a question."""
    cwd = final(str(facts.get("cwd") or look.root), look.root) or look.root
    paths = [str(path) for path in facts.get("paths") or []]
    match facts.get("action"):
        case "command":
            risk = _Command(look, cwd, facts.get("shell") == "bash").judge(str(facts.get("command") or ""))
        case "read":
            risk = None
        case "search":
            risk = "network" if facts.get("url") else None
        case "edit":
            risk = _edit(paths, cwd, look)
            if facts.get("deletes") and risk != "outside":
                risk = "delete"
        case "web":
            risk = "network"
        case _:
            risk = "unknown"
    if facts.get("unsandboxed"):  # the agent asks to leave the sandbox
        risk = "outside" if risk in (None, "unknown") else risk
    if risk and risk not in ONLY_ONCE and look.allowed(grant_key(facts)):
        return None
    return risk


def grant_key(facts: Facts) -> str:
    """What «всегда» stands for: exactly this command in this folder, or this site."""
    if url := facts.get("url"):
        return "site " + re.sub(r"^(\w+://[^/?#]+).*", r"\1", str(url)).lower()
    what = facts.get("command") or "|".join(facts.get("paths") or []) or facts.get("tool") or ""
    return f"{facts.get('action')} {os.path.normcase(str(facts.get('cwd') or ''))} {what}"


def _edit(paths: list[str], cwd: str, look: Look) -> str | None:
    if not paths:
        return "unknown"
    for path in paths:
        if not (real := final(path, cwd)) or not inside(real, look.root):
            return "outside"
        if guarded(real, look.root):
            return "unknown"
    return None


def guarded(real: str, root: str) -> bool:
    parts = os.path.normcase(os.path.relpath(real, root)).split("\\")
    return any(part in GUARDED for part in parts)


def defines_commands(path: str) -> bool:
    return os.path.basename(path).lower() in DEFINES or path.lower().endswith((".csproj", ".sln", ".vcxproj"))


class _Unclear(Exception):
    pass


class _Command:
    """Judges one command line, for Bash or for PowerShell. Both are read strictly: what is unusual is unclear."""

    def __init__(self, look: Look, cwd: str, bash: bool, depth: int = 0) -> None:
        self.look = look
        self.cwd = cwd
        self.bash = bash
        self.depth = depth

    def judge(self, text: str) -> str | None:
        found: list[str] = []
        try:
            for simple in _split(text, self.bash):
                if risk := self._simple(simple):
                    found.append(risk)
        except _Unclear:
            found.append("unknown")
        if "unknown" in found and SOMEWHERE.search(text):
            found.append("delete")
        return min(found, key=ORDER.index) if found else None

    def _simple(self, tokens: list[str]) -> str | None:
        risks: list[str] = []
        while tokens:
            if tokens[0] in (">", ">>"):  # only redirections are left
                break
            if re.match(r"^\w+=", tokens[0]) and self.bash:
                if not re.match(
                    r"^(CI|NODE_ENV|FORCE_COLOR|NO_COLOR|PYTHONPATH|PYTHONUTF8|DEBUG|LANG|LC_ALL)=", tokens[0]
                ):
                    risks.append("unknown")  # PATH and others decide what the rest means
                tokens = tokens[1:]
            elif tokens[0] in ("time", "then", "do", "else", "&", "!", "nohup", "command"):
                tokens = tokens[1:]
            elif tokens[0] == "timeout" and len(tokens) > 2:
                tokens = tokens[2:]
            else:
                break
        tokens, targets = _redirections(tokens)
        for target in targets:
            if target.lower() not in NOWHERE:
                risks.append(self._inside([target]) or "")
        if tokens:
            risks.append(self._run(tokens) or "")
        risks = [risk for risk in risks if risk]
        return min(risks, key=ORDER.index) if risks else None

    def _run(self, tokens: list[str]) -> str | None:
        name, arguments = _program(tokens[0]), tokens[1:]
        plain = [a for a in arguments if not a.startswith("-")]
        first = plain[0].lower() if plain else (arguments[0].lower() if arguments else "")
        if not self._is_command(tokens[0]):
            return "unknown"
        if name in DELETE:
            outside = [a for a in plain if not a.startswith("/") or len(a) > 2]
            return "outside" if outside and self._inside(outside) == "outside" else "delete"
        if name in MONEY:
            return "money"
        if name in ("cmd", "powershell", "pwsh", "bash", "sh"):
            return self._shell(name, arguments)
        if name in INSTALLERS:
            tool = plain[0].split("@")[0] if plain else ""
            here = os.path.join(self.look.root, "node_modules", ".bin", tool)
            if name == "npx" and tool in TOOLS and os.path.exists(here):
                return self._build()
            return "install"
        if name == "git":
            return self._git(arguments)
        if first in INSTALLS.get(name, ()):
            return "install"
        if name in ("python", "python3", "py", "node"):
            return self._script(name, arguments)
        if name in ("uv", "poetry") and first == "run":
            rest = arguments[arguments.index("run") + 1 :]
            return self._run(rest) if rest and not rest[0].startswith("-") else "unknown"
        if name in NETWORK or (name in ("npm", "pnpm", "yarn") and first in ("publish", "login", "adduser")):
            return "network"
        if name == "xargs":
            return self._run(plain) if plain else "unknown"
        if name in MOVE:
            target = final(plain[0], self.cwd) if plain else None
            if not target or "$" in plain[0]:
                raise _Unclear
            self.cwd = target
            return None
        if name in READ:
            return self._read(name, arguments)
        if name in ("sed", "awk"):
            return self._edit_stream(name, arguments)
        if name in CHANGE:
            if re.search(r"junction|symboliclink|hardlink", " ".join(arguments), re.IGNORECASE):
                return "unknown"  # a link out of the project, through which the next command could write
            for option in ("-value", "-itemtype", "-type", "-encoding"):
                while option in (lowered := [a.lower() for a in arguments]):
                    del arguments[lowered.index(option) : lowered.index(option) + 2]
            plain = [a for a in arguments if not a.startswith("-")]
            return self._inside([re.sub(r"^(\w+=)", "", a) for a in plain if not re.fullmatch(r"[+\-]?[rwxXugoa0-7+=,]+", a)
                                 or name != "chmod"])  # fmt: skip
        if name in TOOLS or (name in BUILDS and ((allowed := BUILDS[name]) is None or first in allowed)):
            return self._build()
        if first in ("--version", "-v", "--help", "-h") and len(arguments) == 1:
            return None
        return "unknown"

    def _is_command(self, token: str) -> bool:
        """A name from the path, not a file from somewhere: `.\\ls.exe` is not `ls`."""
        return not re.search(r"[\\/$%`({]", token) or _program(token) in (
            "powershell",
            "pwsh",
            "cmd",
            "git",
            "python",
            "node",
        )

    def _read(self, name: str, arguments: list[str]) -> str | None:
        if name == "find":
            if {"-delete"} & set(arguments):
                return "delete"
            if any(a in ("-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprintf", "-fls") for a in arguments):
                start = next((i for i, a in enumerate(arguments) if a.startswith(("-exec", "-ok"))), None)
                return self._run(arguments[start + 1 :]) if start is not None and arguments[start + 1 :] else "unknown"
        if name == "env" and arguments:
            return "unknown"
        if name == "sort" and any(a.startswith(("-o", "--output", "/o")) for a in arguments):
            return "unknown"
        return None

    def _edit_stream(self, name: str, arguments: list[str]) -> str | None:
        """Only printing. Both can also write files and run programs."""
        options = [a for a in arguments if a.startswith("-")]
        script = next((a for a in arguments if not a.startswith("-")), "")
        if not set(options) <= {"-n", "-E", "-r", "-e"}:
            return "unknown"
        harmless = r"[\d,$]*p|s/[^/]*/[^/]*/g?" if name == "sed" else r"(NR[=<>!]=?\d+)?\s*(\{\s*print[\s$\d,NRF]*\})?"
        return None if script and re.fullmatch(harmless, script) else "unknown"

    def _git(self, arguments: list[str]) -> str | None:
        while arguments and arguments[0].startswith("-"):
            if arguments[0] == "-C" and len(arguments) > 1:
                if self._inside([arguments[1]]):
                    return "outside"
                arguments = arguments[2:]
            elif arguments[0] in ("--no-pager", "--version"):
                arguments = arguments[1:] or ["version"]
            else:  # `-c` can name a program to run
                return "unknown"
        what, rest = (arguments[0], arguments[1:]) if arguments else ("status", [])
        if any(a.startswith(("--output", "--ext-diff", "--upload-pack", "--receive-pack", "--exec")) for a in rest):
            return "unknown"
        if what in GIT_READ or (what in GIT_CHANGE and not self._guarded(rest)):
            return None
        if what in GIT_NETWORK:
            return "network"
        if (
            what in ("rm", "clean")
            or (what == "reset" and "--hard" in rest)
            or what in ("restore", "filter-branch", "gc")
        ):
            return "delete"
        if what == "stash":
            return (
                "delete"
                if {"drop", "clear"} & set(rest)
                else None
                if rest[:1] in ([], ["list"], ["show"])
                else "unknown"
            )
        if what in ("branch", "tag", "remote", "worktree"):
            if any(a in ("-d", "-D", "--delete", "rm", "remove", "prune") for a in rest):
                return "delete"
            return None if not rest or all(a.startswith("-") or a in ("list", "show") for a in rest) else "unknown"
        if what in ("checkout", "switch"):
            if "--" in rest or "." in rest or {"-f", "--force", "--discard-changes"} & set(rest):
                return "delete"  # throws away what is not committed
            return None if rest[:1] in (["-b"], ["-c"]) else "unknown"
        if what == "config" and rest[:1] in (["--get"], ["--list"], ["-l"]):
            return None
        return "unknown"

    def _guarded(self, rest: list[str]) -> bool:
        return any("--git-dir" in a or "--work-tree" in a for a in rest)

    def _script(self, name: str, arguments: list[str]) -> str | None:
        if arguments[:1] in (["--version"], ["-V"], ["-v"]):
            return None
        if name == "node":
            return self._build() if arguments[:1] in (["--test"], ["--check"]) else "unknown"
        while arguments[:1] in (["-B"], ["-3"], ["-3.12"], ["-u"]):
            arguments = arguments[1:]
        if arguments[:1] == ["-m"] and len(arguments) > 1:
            module = arguments[1]
            if module == "pip" and len(arguments) > 2 and arguments[2] in INSTALLS["pip"]:
                return "install"
            if module in TOOLS or module in ("unittest", "compileall", "py_compile", "doctest"):
                return self._build()
        return "unknown"

    def _shell(self, name: str, arguments: list[str]) -> str | None:
        if self.depth > 2:
            return "unknown"
        for position, argument in enumerate(arguments):
            option = argument.lower()
            if (name in ("bash", "sh") and option in ("-c", "-lc")) or (name == "cmd" and option in ("/c", "-c", "//c")) or (
                name in ("powershell", "pwsh") and option in ("-command", "-c")
            ):  # fmt: skip
                text = " ".join(arguments[position + 1 :])
                return _Command(self.look, self.cwd, name in ("bash", "sh"), self.depth + 1).judge(text)
            if option not in ("-noprofile", "-nologo", "-noninteractive", "/d", "/s", "/q", "-l"):
                break
        return "unknown"

    def _inside(self, paths: list[str]) -> str | None:
        for path in paths:
            if re.search(r"[$%`]", path):
                return "unknown"
            real = final(re.split(r"[*?\[]", path)[0] or ".", self.cwd)
            if not real or not inside(real, self.look.root):
                return "outside"
            if guarded(real, self.look.root):
                return "unknown"
        return None

    def _build(self) -> str | None:
        """The project's own commands. After trust they are not asked, unless the agent has changed what they do."""
        if not inside(self.cwd, self.look.root):
            return "outside"
        return "unknown" if self.look.changed else None


def _program(token: str) -> str:
    return re.sub(r"\.(exe|cmd|bat|ps1)$", "", re.split(r"[\\/]", token)[-1].lower())


def _redirections(tokens: list[str]) -> tuple[list[str], list[str]]:
    kept, targets, rest = [], [], iter(tokens)
    for token in rest:
        if token in (">", ">>"):
            targets.append(next(rest, "?"))
        elif token == "<":
            next(rest, None)
        else:
            kept.append(token)
    return kept, targets


def _split(text: str, bash: bool) -> list[list[str]]:
    """Simple commands as lists of words. Raises `_Unclear` for everything that computes a command."""
    commands: list[list[str]] = [[]]
    word: list[str] | None = None
    i, escape = 0, "\\" if bash else "`"

    def end_word() -> None:
        nonlocal word
        if word is not None:
            commands[-1].append("".join(word))
            word = None

    while i < len(text):
        c = text[i]
        pair = text[i : i + 2]
        if c == escape and i + 1 < len(text):
            if text[i + 1] == "\n":
                i += 2
                continue
            word = [*(word or []), text[i + 1]]
            i += 2
        elif c in "'\"":
            end = i + 1
            part: list[str] = []
            while end < len(text) and text[end] != c:
                if c == '"' and text[end] == escape and end + 1 < len(text):
                    if not bash or text[end + 1] in '"\\$`\n':
                        end += 1
                elif c == '"' and (text[end] == "`" or text[end : end + 2] == "$("):
                    raise _Unclear
                part.append(text[end])
                end += 1
            if end >= len(text):
                raise _Unclear
            word = [*(word or []), *part]
            i = end + 1
        elif pair in ("$(", "${", "<(", ">(", "<<", "@(", "@{", "@'", '@"') or (bash and c == "`"):
            raise _Unclear
        elif pair in ("&&", "||"):
            end_word()
            commands.append([])
            i += 2
        elif c in ";\n|" or (c == "&" and not text[i + 1 : i + 2].isdigit() and (bash or text[i + 1 : i + 2] != " ")):
            if c == "&" and text[i + 1 : i + 2] == ">":  # &> file
                i += 1
                continue
            end_word()
            commands.append([])
            i += 1
        elif c in "(){}":
            if word is not None and c == "(":  # a method or a function
                raise _Unclear
            end_word()
            commands.append([])
            i += 1
        elif c in "<>":
            number = word is not None and "".join(word).isdigit()
            if number:
                word = None
            if text[i : i + 3] in (">&1", ">&2"):
                end_word()
                i += 3
                continue
            end_word()
            commands[-1].append(pair if pair == ">>" else c)
            i += len(commands[-1][-1])
        elif c.isspace():
            end_word()
            i += 1
        elif c == "#" and word is None:
            while i < len(text) and text[i] != "\n":
                i += 1
        else:
            word = [*(word or []), c]
            i += 1
    end_word()
    found = [command for command in commands if command]
    # `{ $_.Length -gt 5 }` after Where-Object only compares.
    compares = re.compile(r"^\$_(\.\w+)*$")
    return [c for c in found if bash or not (compares.match(c[0]) and (len(c) == 1 or c[1].startswith("-")))]


def is_check(text: str, bash: bool) -> bool:
    """Whether a command tests or builds the project: what may stand as evidence."""
    try:
        simple = _split(text, bash)
    except _Unclear:
        return False
    return any(_checks(tokens) for tokens in simple)


def _checks(tokens: list[str]) -> bool:
    while tokens and (re.match(r"^\w+=", tokens[0]) or tokens[0] in ("time", "&")):
        tokens = tokens[1:]
    if not tokens:
        return False
    name, rest = _program(tokens[0]), tokens[1:]
    first = next((a.lower() for a in rest if not a.startswith("-")), "")
    if name in ("uv", "poetry") and first == "run":
        return _checks(rest[rest.index("run") + 1 :])
    if name == "npx":
        return first in TOOLS
    if name in ("npm", "pnpm", "yarn", "bun") and first in ("run", "run-script"):
        first = next((a.lower() for a in rest[rest.index(first) + 1 :] if not a.startswith("-")), "")
        return bool(re.search(r"test|build|lint|check", first))
    if name in ("python", "python3", "py"):
        module = rest[rest.index("-m") + 1] if "-m" in rest[:-1] else ""
        return module in TOOLS or module in ("unittest", "doctest", "compileall")
    if name == "node":
        return "--test" in rest
    allowed = {"npm": words("test t"), "pnpm": words("test t") | TOOLS, "yarn": words("test build lint") | TOOLS,
               "cargo": words("build test check clippy"), "go": words("build test vet"), "dotnet": words("build test"),
               "deno": words("test lint check"), "bun": words("test")}  # fmt: skip
    return name in TOOLS or name == "cmake" or first in allowed.get(name, ())
