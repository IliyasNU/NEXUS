"""What a user or a planning agent submits. Validated before anything is stored."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from .util import NexusError

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
Autonomy = Literal["manual", "supervised", "autonomous"]
RESERVED_CHECK_IDS = {"setup"}


class InvalidPlan(NexusError):
    def __init__(self, error: ValidationError) -> None:
        self.issues: list[dict[str, Any]] = [
            {"where": ".".join(map(str, e["loc"])), "code": e["type"], "text": e["msg"], "values": e.get("ctx", {})}
            for e in error.errors()
        ]
        lines = "\n".join(f"{i['where'] or 'plan'}: {i['text']}" for i in self.issues)
        super().__init__("The plan is not valid:\n{issues}", issues=lines)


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
            raise PydanticCustomError("reserved_id", "'{id}' is a reserved check id", {"id": value})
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
    priority: int = Field(0, ge=-1000, le=1000)
    review: bool | None = None
    agent: str | None = None

    @model_validator(mode="after")
    def _references(self) -> TaskSpec:
        _unique([c.id for c in self.checks], f"check ids of task {self.key}")
        _unique([c.id for c in self.criteria], f"criterion ids of task {self.key}")
        known = {c.id for c in self.checks}
        for criterion in self.criteria:
            if criterion.check and criterion.check not in known:
                raise PydanticCustomError(
                    "unknown_check",
                    "task {task}: criterion {id} refers to unknown check {check}",
                    {"task": self.key, "id": criterion.id, "check": criterion.check},
                )
        return self


class ObjectiveSpec(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    autonomy: Autonomy = "supervised"
    checks: list[CheckSpec] = []
    tasks: list[TaskSpec] | None = None
    protected_files: dict[str, Annotated[str, StringConstraints(strip_whitespace=False)]] = {}
    """Check files owned by NEXUS: path in the repository to content, to the last byte."""

    @field_validator("protected_files")
    @classmethod
    def _inside(cls, files: dict[str, str]) -> dict[str, str]:
        for name in files:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] in (".git", ".nexus"):
                raise PydanticCustomError(
                    "bad_path", "protected file '{path}' must be a normal path inside the repository", {"path": name}
                )
        return files

    @model_validator(mode="after")
    def _graph(self) -> ObjectiveSpec:
        _unique([c.id for c in self.checks], "objective check ids")
        if self.tasks is not None:
            if not self.tasks:
                raise PydanticCustomError("no_tasks", "the plan has no tasks")
            check_graph(self.tasks)
        return self


def check_graph(tasks: list[TaskSpec]) -> None:
    _unique([t.key for t in tasks], "task keys")
    waiting = {t.key: set(t.depends_on) for t in tasks}
    for key, deps in waiting.items():
        if missing := deps - set(waiting):
            context = {"task": key, "names": ", ".join(sorted(missing))}
            raise PydanticCustomError("unknown_task", "task {task} depends on unknown tasks: {names}", context)
    while waiting:
        free = [key for key, deps in waiting.items() if not deps]
        if not free:
            context = {"names": ", ".join(sorted(waiting))}
            raise PydanticCustomError("cycle", "the dependencies form a cycle: {names}", context)
        for key in free:
            del waiting[key]
        for deps in waiting.values():
            deps.difference_update(free)


def _unique(values: list[str], what: str) -> None:
    if len(values) != len(set(values)):
        repeated = ", ".join(sorted({v for v in values if values.count(v) > 1}))
        raise PydanticCustomError("not_unique", "{what} are not unique: {names}", {"what": what, "names": repeated})


def validate(data: Any) -> ObjectiveSpec:
    try:
        return ObjectiveSpec.model_validate(data)
    except ValidationError as error:
        raise InvalidPlan(error) from error


def parse_yaml(text: str, name: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise NexusError("Cannot read {path}: {error}", path=name, error=error) from error
    if not isinstance(data, dict):
        raise NexusError("{path} does not contain a plan", path=name)
    return data


def load_file(path: Path) -> ObjectiveSpec:
    """Read a plan from YAML. `protected_dir` pulls in check files from next to the plan."""
    data = parse_yaml(_read(path), str(path))
    if "protected_dir" in data:
        files = _directory(path.parent, str(data.pop("protected_dir")))
        more = data.get("protected_files") or {}
        data["protected_files"] = files | more if isinstance(more, dict) else more  # `validate` objects to the rest
    return validate(data)


def _read(path: Path) -> str:
    try:
        return path.read_bytes().decode()  # `read_text` would change the line ends of a check file
    except (OSError, UnicodeDecodeError) as error:
        raise NexusError("Cannot read {path}: {error}", path=path, error=error) from error


def _directory(parent: Path, name: str) -> dict[str, str]:
    """The files of a directory next to the plan. Its name, as written there, is also its place in the project."""
    place = PurePosixPath(name)
    if place.is_absolute() or ".." in place.parts or not place.parts:
        raise NexusError("protected_dir must be a directory next to the plan, for example tests/acceptance")
    root = parent / place
    if not root.is_dir():
        raise NexusError("protected_dir {path} does not exist", path=root)
    found = (f for f in sorted(root.rglob("*")) if f.is_file() and "__pycache__" not in f.parts)
    return {(place / file.relative_to(root).as_posix()).as_posix(): _read(file) for file in found}


_LATIN = "a b v g d e e zh z i y k l m n o p r s t u f kh ts ch sh shch  y  e yu ya".split(" ")
_CYRILLIC = str.maketrans(dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", _LATIN, strict=True)))


def slug(text: str, limit: int = 40) -> str:
    """A branch-safe ASCII name. Russian titles are written in Latin letters."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower().translate(_CYRILLIC)).strip("-")[:limit].strip("-") or "result"
