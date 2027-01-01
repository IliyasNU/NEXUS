# Architecture decision records

Each record states the decision, why, what it costs, and what would make us revisit it.

| # | Decision |
|---|---|
| [0001](0001-context-is-rebuilt-not-transferred.md) | Context is rebuilt from evidence, not transferred from a conversation |
| [0002](0002-sqlite-by-default-postgres-supported.md) | SQLite by default, PostgreSQL supported, one writer at a time |
| [0003](0003-detached-run-supervisor.md) | Every process runs under a detached supervisor with its own run directory |
| [0004](0004-git-hub-and-disposable-workspaces.md) | A private git hub, disposable workspaces, NEXUS-owned history |
| [0005](0005-separation-of-duties.md) | Separation of duties: author, verifier, reviewer, human |
| [0006](0006-providers-through-official-clis.md) | Providers are driven through their official CLIs on existing subscriptions |
| [0007](0007-spending-is-off-by-default.md) | Paid usage is off by default and enforced in three places |
| [0008](0008-static-dashboard-no-containerised-orchestrator.md) | Static dashboard served by the API; the orchestrator is not containerised |
| [0009](0009-one-package-one-installer.md) | One package with everything in it, one installer, and a way to outlive a WSL window |
| [0010 · ORBIT](0010-orbit.md) | ORBIT can read one project and open drafts without the dashboard key |
| [0010 · Chat](0010-conversations-beside-objectives.md) | Conversations stand beside objectives, and the whole text goes along |
