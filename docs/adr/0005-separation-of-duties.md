# 0005. Separation of duties: author, verifier, reviewer, human

Status: accepted

## Decision

- **Verifier**: a separate process on a clean export of the exact commit. Protected check files
  come from NEXUS and overwrite whatever the repository contains, so editing a test does not
  help an agent pass it.
- **Reviewer**: an agent that wrote no part of the task. The rule is enforced when a reviewer is
  chosen and again when the verdict is recorded. If no such agent exists, a human reviews.
- **Human**: plans, spending and final acceptance need a human principal. Agent-facing surfaces
  (MCP, run tools) have no approval operation at all.

## Limits

Agents run as the same OS user. A *malicious* agent with an unrestricted shell could read the
NEXUS token or edit the database file. With `isolation = "bwrap"` the NEXUS home is hidden from
the agent, which closes this. Without it, the rules hold against mistakes, not against attacks.
`nexus doctor` reports which case applies.
