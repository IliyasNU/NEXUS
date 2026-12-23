"""What a user or a planning agent submits. Validated before anything is stored."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .util import NexusError

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
Autonomy = Literal["manual", "supervised", "autonomous"]
RESERVED_CHECK_IDS = {"setup"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CheckSpec(Strict):
    id: Key
    run: str = Field(min_length=1)
    timeout: float = Field(300, gt=0, le=7200)

    @field_validator("id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value in RESERVED_CHECK_IDS:
            raise ValueError(f"'{value}' is a reserved check id")
        return value


class Criterion(Strict):
    id: Key
    text: str = Field(min_length=1)
    check: Key | None = None


class TaskSpec(Strict):
    key: Key
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    depends_on: list[Key] = []
    needs: list[str] = []
    paths: list[str] = []
    criteria: list[Criterion] = []
    checks: list[CheckSpec] = []
    priority: int = 0
    review: bool | None = None
    agent: str | None = None

    @model_validator(mode="after")
    def _references(self) -> TaskSpec:
        _unique([c.id for c in self.checks], f"check ids of task {self.key}")
        _unique([c.id for c in self.criteria], f"criterion ids of task {self.key}")
        known = {c.id for c in self.checks}
        for criterion in self.criteria:
            if criterion.check and criterion.check not in known:
                raise ValueError(f"task {self.key}: criterion {criterion.id} refers to unknown check {criterion.check}")
        return self


class ObjectiveSpec(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    autonomy: Autonomy = "supervised"
    checks: list[CheckSpec] = []
    tasks: list[TaskSpec] | None = None
    protected_files: dict[str, str] = {}
    """Check files owned by NEXUS: path in the repository to content."""

    @field_validator("protected_files")
    @classmethod
    def _inside(cls, files: dict[str, str]) -> dict[str, str]:
        for name in files:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] in (".git", ".nexus"):
                raise ValueError(f"protected file {name!r} must be a normal path inside the repository")
        return files

    @model_validator(mode="after")
    def _graph(self) -> ObjectiveSpec:
        _unique([c.id for c in self.checks], "objective check ids")
        if self.tasks is not None:
            if not self.tasks:
                raise ValueError("the plan has no tasks")
            check_graph(self.tasks)
        return self


def check_graph(tasks: list[TaskSpec]) -> None:
    _unique([t.key for t in tasks], "task keys")
    waiting = {t.key: set(t.depends_on) for t in tasks}
    for key, deps in waiting.items():
        if missing := deps - set(waiting):
            raise ValueError(f"task {key} depends on unknown tasks: {', '.join(sorted(missing))}")
    while waiting:
        free = [key for key, deps in waiting.items() if not deps]
        if not free:
            raise ValueError(f"the dependencies form a cycle: {', '.join(sorted(waiting))}")
        for key in free:
            del waiting[key]
        for deps in waiting.values():
            deps.difference_update(free)


def _unique(values: list[str], what: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{what} are not unique")


def validate(data: Any) -> ObjectiveSpec:
    try:
        return ObjectiveSpec.model_validate(data)
    except ValidationError as error:
        raise NexusError(explain(error)) from error


def explain(error: ValidationError) -> str:
    lines = [
        f"{'.'.join(map(str, e['loc'])) or 'plan'}: {e['msg'].removeprefix('Value error, ')}" for e in error.errors()
    ]
    return "The plan is not valid:\n" + "\n".join(lines)


def load_file(path: Path) -> ObjectiveSpec:
    """Read a plan from YAML. `protected_dir` pulls in check files from next to the plan."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise NexusError(f"Cannot read {path}: {error}") from error
    if not isinstance(data, dict):
        raise NexusError(f"{path} does not contain a plan")
    if directory := data.pop("protected_dir", None):
        root = (path.parent / directory).resolve()
        if not root.is_dir():
            raise NexusError(f"protected_dir {root} does not exist")
        files = data.setdefault("protected_files", {})
        for file in sorted(root.rglob("*")):
            if file.is_file() and "__pycache__" not in file.parts:
                files[f"{root.name}/{file.relative_to(root).as_posix()}"] = file.read_text(encoding="utf-8")
    return validate(data)


def slug(text: str, limit: int = 40) -> str:
    """A branch-safe ASCII name. Titles without Latin letters fall back to 'result'."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-") or "result"
