# 0006. Providers are driven through their official CLIs on existing subscriptions

Status: accepted

## Decision

- An adapter starts the provider's own unmodified CLI in its documented headless mode. NEXUS
  never reads, stores or forwards provider credentials.
- One account per provider. NEXUS does not rotate accounts of the same provider to get around
  limits. Moving work to *another* provider the user pays for is the intended use.
- Products without an automation API (ChatGPT dots, Claude Duet, IDEs) are collaborators, not
  schedulable workers. They take part through a handoff bundle or the MCP server, and their
  results pass the same verification. NEXUS does not automate their web interfaces.
- Quota numbers are shown only if the provider reported them, with source and time. Otherwise
  the value is "unknown". It is never estimated silently.

## Consequences

- CLI output formats change. Parsers tolerate unknown events, and contract tests run against
  the real binaries.
- Terms of service can change. The matrix in [providers.md](../providers.md) carries dates.
