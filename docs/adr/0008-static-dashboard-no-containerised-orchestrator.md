# 0008. Static dashboard served by the API; the orchestrator is not containerised

Status: accepted

## Decision

- The dashboard is a Next.js static export served by FastAPI: one process and one port, and no
  Node.js at runtime. It is needed only to build the pages.
- The dashboard decides nothing. What it shows comes ready from the read models, with the Russian
  wording that the command line uses too, and what it does goes through the same commands.
- One event stream says *that* something changed. The pages then read again what they show, so a
  missed message can never leave a wrong picture for longer than until the next one.
- Signing in: the link from `nexus open` or `nexus link` carries the key behind the `#`, which browsers do not send
  anywhere. The page removes it from the address, keeps it in its own storage and sends it in a header.
- NEXUS runs directly on the host (WSL2), not in Docker. Agent CLIs need the user's logins and
  toolchains, and mounting those into a container gives up the isolation that would justify it.
  Docker is offered for PostgreSQL only.
