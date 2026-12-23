"""All known adapters."""

from __future__ import annotations

from typing import Any

from ..util import NexusError
from .base import Adapter
from .mock import MockAdapter

ADAPTERS: dict[str, type[Adapter]] = {cls.name: cls for cls in (MockAdapter,)}


def adapter_for(name: str, config: dict[str, Any] | None = None) -> Adapter:
    if name not in ADAPTERS:
        raise NexusError(f"Unknown adapter {name}. Known: {', '.join(sorted(ADAPTERS))}")
    return ADAPTERS[name](config)
