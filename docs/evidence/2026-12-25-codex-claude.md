# `nexus demo` on 2026-12-25

| | |
|---|---|
| NEXUS | 1.0.0 |
| System | Ubuntu 24.04.5 LTS, Linux 6.18.58.1-microsoft-standard-WSL2 |
| Sandbox | on |
| Agents | CLI (model service not independently verified) |
| Quota cutoff | simulated |
| Handoff | confirmed |
| codex | OpenAI Codex, 0.180.0 |
| claude-code | Claude Code, 2.1.357 |
| State of the objective | accepted |

| Run | By | Outcome | Seconds | Checks passed | Tokens in, cached, out |
|---|---|---|---|---|---|
| work | codex | quota_exhausted | 16.7 |  |  |
| verify | NEXUS | completed | 4.2 | 2 of 5 |  |
| work | claude-code | completed | 29.4 |  | 11252, 45309, 3558 |
| verify | NEXUS | completed | 1.5 | 5 of 5 |  |
| verify | NEXUS | completed | 1.0 | 1 of 1 |  |

What claude-code was told, without the conversation of the agent before it: add passed, list passed, done failed, delete failed, persist failed.
