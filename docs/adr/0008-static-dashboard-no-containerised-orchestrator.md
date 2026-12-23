# 0008. Static dashboard served by the API; the orchestrator is not containerised

Status: accepted

## Decision

- The dashboard is a Next.js static export served by FastAPI: one process and one port, and no
  Node.js at runtime.
- NEXUS runs directly on the host (WSL2), not in Docker. Agent CLIs need the user's logins and
  toolchains, and mounting those into a container gives up the isolation that would justify it.
  Docker is offered for PostgreSQL only.
