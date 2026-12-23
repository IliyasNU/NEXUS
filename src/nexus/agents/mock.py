"""Adapter for the simulated agent. Its results are always labelled as simulated."""

from __future__ import annotations

import json
import sys

from . import mock_cli
from .base import Adapter, Capabilities, Event, Job, Launch, Probe


class MockAdapter(Adapter):
    name = "mock"
    title = "Simulated agent"
    provider = "simulated"
    capabilities = Capabilities(
        automated=True, structured_output=True, usage=True, quota=True, cost=True, status="simulated",
        note="Deterministic script for tests and demos. No model is involved.",
    )  # fmt: skip

    def launch(self, job: Job) -> Launch:
        behaviour = {**self.config.get("behaviour", {}), "kind": job.kind}
        return Launch(
            [sys.executable, "-I", mock_cli.__file__, json.dumps(behaviour)], self.environment(job.billing), job.prompt
        )

    def parse(self, stream: str, line: str) -> list[Event]:
        try:
            raw = json.loads(line)
            return [Event(raw.pop("kind"), raw.pop("text", ""), raw)]
        except (json.JSONDecodeError, KeyError, AttributeError, TypeError):
            return [Event("note", line)] if line.strip() else []

    def probe(self) -> Probe:
        return Probe("ready", version="simulated")
