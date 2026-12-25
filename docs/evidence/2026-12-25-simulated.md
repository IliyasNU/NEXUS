# `nexus demo` on 2026-12-25

| | |
|---|---|
| NEXUS | 1.0.0 |
| System | Ubuntu 24.04.5 LTS, Linux 6.18.58.1-microsoft-standard-WSL2 |
| Sandbox | on |
| Agents | simulated |
| Quota cutoff | simulated |
| Handoff | confirmed |
| alpha | Simulated agent, no version |
| beta | Simulated agent, no version |
| State of the objective | accepted |

| Run | By | Outcome | Seconds | Checks passed | Tokens in, cached, out |
|---|---|---|---|---|---|
| work | alpha | quota_exhausted | 3.4 |  |  |
| verify | NEXUS | completed | 1.0 | 2 of 5 |  |
| work | beta | completed | 2.1 |  | 3000, ?, 600 |
| verify | NEXUS | completed | 1.0 | 5 of 5 |  |
| verify | NEXUS | completed | 1.0 | 1 of 1 |  |

What beta was told, without the conversation of the agent before it: add passed, list passed, done failed, delete failed, persist failed.
