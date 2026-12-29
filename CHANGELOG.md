# Changelog

## 1.0.0

The first release. What each part has been checked with is listed in the
[README](https://github.com/IliyasNU/NEXUS#what-works-and-how-we-know).

**Continuity.** Independent AI coding agents continue each other's work. NEXUS saves the files while an agent
works, runs the acceptance checks on exactly those files, and gives the next agent a brief built from that
evidence. This covers usage limits, crashes, hangs, pauses and restarts of NEXUS itself. Codex and Claude Code have
continued each other's work on real subscriptions, in both directions.

**Agents.** Claude Code, OpenAI Codex and Google Antigravity on the subscriptions you are signed in to; any MCP
client; ChatGPT dots, Claude Duet or a person through a file that goes out and comes back. Each can have a
sign-in of its own. Paid API usage stays off until you authorise an amount.

**Work.** An agent writes the plan or you do. Independent tasks run at the same time, conflicts are merged, checks
run again after merging, and nobody reviews their own work. Three levels of autonomy.

**Dashboard.** In Russian: task graph, live output, diffs, pictures and downloads, limits, shared memory,
decisions, history, notifications of the browser. Everything also works from the command line.

**Installation.** One command for Ubuntu 24.04, also in WSL2. NEXUS runs in the background and can start with the
computer. SQLite by default, PostgreSQL if you want it.
