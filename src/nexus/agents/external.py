"""Collaborators that NEXUS cannot start: people, chat assistants and MCP clients.

They get the same packet as everybody else, and their result goes through the same checks.
"""

from __future__ import annotations

from .base import Adapter, Capabilities, Event, Job, Launch, Probe


class External(Adapter):
    def launch(self, job: Job) -> Launch:
        raise NotImplementedError("external agents are not started by NEXUS")

    def parse(self, stream: str, line: str) -> list[Event]:
        return []

    def probe(self) -> Probe:
        return Probe("ready", detail="works on its own schedule")


class Manual(External):
    """ChatGPT dots, Claude Duet, any chat, or you yourself: work travels as a handoff bundle."""

    name = "manual"
    title = "Manual handoff"
    provider = "manual"
    capabilities = Capabilities(
        automated=False, status="manual",
        note="For ChatGPT dots, Claude Duet or a person. You carry the bundle there and the result back.",
    )  # fmt: skip


class McpClient(External):
    """Any agent that connects to the NEXUS MCP server and takes tasks by itself."""

    name = "mcp"
    title = "MCP client"
    provider = "mcp"
    capabilities = Capabilities(
        automated=False, status="verified", note="Connects to NEXUS over MCP and claims tasks on its own."
    )
