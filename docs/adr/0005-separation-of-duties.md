# 0005. Separation of duties: author, verifier, reviewer, human

Status: accepted

## Decision

- **Verifier**: a separate process on a clean export of the exact commit. Protected check files
  come from NEXUS and overwrite whatever the repository contains, so editing a test does not
  help an agent pass it. The agent finds copies of them at their real paths and can run them.
  What it changes there is neither saved nor used.
- **Reviewer**: an agent that wrote no part of the task. The rule is enforced when a reviewer is
  chosen and again when the verdict is recorded. If no such agent exists, a human reviews.
- **Human**: plans, spending and final acceptance need a human principal. Agent-facing surfaces
  (MCP, run tools) have no approval operation at all.

## Limits

Agents run as the same OS user. A *malicious* agent with an unrestricted shell could read the
NEXUS token or edit the database file. NEXUS therefore starts agents in a bubblewrap sandbox
whenever that works on the machine. It hides the NEXUS home, credential stores, the sign-ins of
the other agents, and the sockets that lead out of it (Docker, D-Bus, Windows interop). Without
it, the rules hold against mistakes, not against attacks. `nexus doctor` reports which case applies.

Two things stay open. The network does, because agents have to reach their provider. And an MCP
client is started by the user, not by NEXUS, so it runs outside of the sandbox.
