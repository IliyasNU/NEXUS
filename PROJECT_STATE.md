# Project state

As of 2026-12-31. The state of every single feature is in the
[README](README.md#what-works-and-how-we-know), together with what *verified*, *contract-tested*,
*experimental*, *simulated* and *planned* mean. This page says how far the milestones of the
[ROADMAP](ROADMAP.md) are and, above all, what nobody has checked yet.

## Milestones

| # | State | Shown by |
|---|---|---|
| M0 Research and design | done | [providers.md](docs/providers.md), [decision records](docs/adr/README.md) |
| M1 Durable core and continuity | done, with simulated agents | `nexus demo`, [test_handoff.py](tests/test_handoff.py). [test_recovery.py](tests/test_recovery.py) kills the daemon at each of the eleven points where it has just written something |
| M2 Real CLI agents | done, with simulated cut-offs | [Two real subscriptions](docs/evidence/2026-12-25-wsl.md): Codex began and Claude Code finished, and the other way round, 5 of 5 checks each time. The limit itself was simulated. How the programs refuse at a real one is contract-tested ([test_contracts.py](tests/test_contracts.py)) |
| M3 Task graphs in parallel | done, with simulated agents | [test_scheduling.py](tests/test_scheduling.py) |
| M4 Control and trust | done, with simulated agents | [test_integrity.py](tests/test_integrity.py), [test_spending.py](tests/test_spending.py) |
| M5 API and MCP | done | [test_api.py](tests/test_api.py), [test_mcp.py](tests/test_mcp.py) |
| M6 Dashboard | done | [dashboard.spec.ts](web/e2e/dashboard.spec.ts) clicks through it in Chromium |
| M7 Hardening | done | [test_isolation.py](tests/test_isolation.py). Reviewers who had not written the code went through the core, then through the command line, the API and the dashboard, and last through the fixes that came out of it. Before 1.0, one more read the code again and another one walked through installation, guide and dashboard as a new user. What they found is fixed and has a test, `tests/test_review_*.py` for the core and the rest next to what it concerns, or it is named as a limit in [ADR 0005](docs/adr/0005-separation-of-duties.md) |
| M8 A product, not a repository | done | [test_daemon.py](tests/test_daemon.py), [test_manage.py](tests/test_manage.py), the jobs `package`, `wsl` and `dashboard` of [ci.yml](.github/workflows/ci.yml), and the measurements below |

CI runs all of this on every push: the suite on SQLite, on PostgreSQL and inside of WSL2 on Windows, with the
sandbox and the real `codex` and `claude` programs, and the dashboard in a browser.

## Measured

On a cloud machine with four processors, all of it with simulated agents:

| What | Result |
|---|---|
| Trouble without a pause ([soak.py](tests/soak.py)): agents that fail, hang and run out of quota, a user who pauses, cancels and reassigns, a daemon that is killed every few minutes | Two runs of 75 and 60 minutes: 611 objectives, some 5,600 runs of agents, 54 restarts. Nothing was lost, stuck, broken or left running, and memory, open files and threads did not grow |
| A repository with 60,000 files and 440 MB of history | A step of the loop takes 2 seconds at most, so a pause takes effect at once. Before 1.0 it took 41 |
| A disk that fills up in the middle of the work | The daemon stays, nothing is lost, and the work goes on as soon as there is room |

The long runs found what no test had: every attempt at a task kept a copy of the whole repository until the task was
done. Now only the last one does.

## Not checked by anybody yet

- **A real limit.** No subscription has run out while NEXUS was watching. The refusals it knows come from the
  programs themselves, with a scripted server behind them.
- **Larger work with real agents.** Two real agents have finished the sample project, not a week of somebody's work.
- **Windows 11 without a window.** The dashboard and a project on drive C [were seen](docs/evidence/2026-12-25-wsl.md) on
  Windows 11. That NEXUS stays when every window is closed, and starts with Windows, is shown on Windows Server 2025 only.
- **Conversations with real subscriptions.** The real programs have been driven with a scripted server only.
- **Antigravity.** The adapter follows the vendor's documentation and has never met the program.
- **ChatGPT dots and Claude Duet.** The exchange of files is tested, a real round trip is not.
- **Hours with real agents.** The longest real run took minutes. That the time of day jumps when a laptop
  has slept is tested with a clock that jumps, not with a laptop.

## Known limits

- NEXUS is as good as the acceptance checks. A task without checks can be handed over, but what remains to
  be done is then only what the last agent claimed. The brief says so.
- What an agent thought and never wrote down is lost
  ([ADR 0001](docs/adr/0001-context-is-rebuilt-not-transferred.md)).
- Agents run as your user. Without a working sandbox the rules hold against mistakes, not against
  attacks ([ADR 0005](docs/adr/0005-separation-of-duties.md)).
- Files that git ignores do not travel between agents. Every run starts from a clean copy, so projects
  with dependencies need setup commands ([ADR 0004](docs/adr/0004-git-hub-and-disposable-workspaces.md)).
- One user and one machine ([ADR 0002](docs/adr/0002-sqlite-by-default-postgres-supported.md)).
