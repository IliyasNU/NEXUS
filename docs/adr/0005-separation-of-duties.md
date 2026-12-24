# 0005. Separation of duties: author, verifier, reviewer, human

Status: accepted

## Decision

- **Verifier**: a separate process on a clean export of the exact commit. Protected check files
  come from NEXUS and overwrite whatever the repository contains, so editing a test does not
  help an agent pass it. The agent finds copies of them at their real paths and can run them.
  What it changes there is neither saved nor used.
- **Reviewer**: an agent that wrote no part of the task. The rule is enforced when a reviewer is
  chosen and again when the verdict is recorded. If no such agent exists, a human reviews.
  Instruction files such as `AGENTS.md` are shown to a reviewer as they were before the change:
  a CLI obeys them, so the author would otherwise write the reviewer's orders.
- **Human**: plans, spending and final acceptance need a human principal. Agent-facing surfaces
  (MCP, run tools) have no approval operation at all.

## Limits

Agents run as the same OS user. A *malicious* agent with an unrestricted shell could read the
NEXUS token or edit the database file. NEXUS therefore starts agents in a bubblewrap sandbox
whenever that works on the machine. It hides the NEXUS home, credential stores, the sign-ins of
the other agents, and the sockets that lead out of it (Docker, D-Bus, Windows interop). In the
directory of the agent's own CLI, settings, instructions and scripts are read-only, and the other
directories (conversations, shell snapshots) are out of reach: the user's sessions use them too, and
those have no sandbox. Without it, the rules hold against mistakes, not against attacks.
`nexus doctor` reports which case applies.

What stays open:

- The network, because agents have to reach their provider.
- An MCP client is started by the user, not by NEXUS, so it runs outside of the sandbox.
- An agent can read what the user can read, apart from the places named above. Other projects are
  not hidden, only protected from changes.
- The directory of a CLI has to stay writable for the renewal of the sign-in. So a settings file that
  does not exist yet can be created, and one that is a symbolic link, as tools for dotfiles make them,
  can be replaced: a mount covers neither. The data next to the sign-in, such as the databases of
  Codex, can be read and changed. `nexus agent login` closes this for Claude Code and Codex: the
  agent gets a sign-in of its own below the NEXUS home, and the usual directory is then hidden. It is
  not the default because it asks the user to sign in twice. `nexus doctor` names settings that are
  links.
- `~/.cache` and `~/.npm` are shared by all agents, the checks and the user. Without them every
  install starts from zero. A manipulated package in such a cache would reach all of them.
- The checks run the project's code, and that is the agent's code. A `conftest.py` or a module that
  shadows a library can change what a protected test sees. NEXUS cannot tell this from ordinary
  work, so the reviewer is told to look for it.
