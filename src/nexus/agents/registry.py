"""All known adapters."""

from __future__ import annotations

from typing import Any

from ..util import NexusError
from .antigravity import Antigravity
from .base import Adapter
from .claude_code import ClaudeCode
from .codex import Codex
from .external import Manual, McpClient
from .gemini_cli import GeminiCli
from .mock import MockAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    cls.name: cls for cls in (ClaudeCode, Codex, Antigravity, GeminiCli, Manual, McpClient, MockAdapter)
}


def adapter_for(name: str, config: dict[str, Any] | None = None) -> Adapter:
    if name not in ADAPTERS:
        raise NexusError("Unknown adapter {name}. Known: {known}", name=name, known=", ".join(sorted(ADAPTERS)))
    return ADAPTERS[name](config)
