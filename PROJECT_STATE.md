# Project state

As of 2026-12-24. The state of every single feature is in the
[README](README.md#what-works-and-how-we-know), together with what *verified*, *contract-tested*,
*experimental*, *simulated* and *planned* mean. This page says how far the milestones of the
[ROADMAP](ROADMAP.md) are and, above all, what nobody has checked yet.

## Milestones

| # | State | Shown by |
|---|---|---|
| M0 Research and design | done | [providers.md](docs/providers.md), [decision records](docs/adr/README.md) |
| M1 Durable core and continuity | done, with simulated agents | `nexus demo`, [test_handoff.py](tests/test_handoff.py). [test_recovery.py](tests/test_recovery.py) kills the daemon at each of the eleven points where it has just written something |
| M2 Real CLI agents | **partly** | Codex to Claude Code and back, with the real programs and a scripted model ([test_contracts.py](tests/test_contracts.py)). Claude Code finished the work of a simulated agent on a real subscription ([test_live.py](tests/test_live.py), run by hand). Two real accounts in one run are missing |
| M3 Task graphs in parallel | done, with simulated agents | [test_scheduling.py](tests/test_scheduling.py) |
| M4 Control and trust | done, with simulated agents | [test_integrity.py](tests/test_integrity.py), [test_spending.py](tests/test_spending.py) |
| M5 API and MCP | done | [test_api.py](tests/test_api.py), [test_mcp.py](tests/test_mcp.py) |
| M6 Dashboard | done | [dashboard.spec.ts](web/e2e/dashboard.spec.ts) clicks through it in Chromium |
| M7 Hardening | done | [test_isolation.py](tests/test_isolation.py). Reviewers who had not written the code went through the core, then through the command line, the API and the dashboard, and last through the fixes that came out of it. What they found is fixed and has a test, `tests/test_review_*.py` for the core and the rest next to what it concerns, or it is named as a limit in [ADR 0005](docs/adr/0005-separation-of-duties.md) |
| M8 A product, not a repository | done on Ubuntu, **open in WSL2** | [test_daemon.py](tests/test_daemon.py), [test_manage.py](tests/test_manage.py), the jobs `package` and `dashboard` of [ci.yml](.github/workflows/ci.yml), and the measurements below |

CI runs all of this on every push: the suite on SQLite and on PostgreSQL, with the sandbox and the real
`codex` and `claude` programs, and the dashboard in a browser.

## Not checked by anybody yet

- **Two real providers in one run.** The machine this was built on is signed in to Claude Code only.
- **WSL2 itself.** Everything ran on Ubuntu 24.04, on a cloud machine and on GitHub's runners.
- **Antigravity.** The adapter follows the vendor's documentation and has never met the program.
- **ChatGPT dots and Claude Duet.** The exchange of files is tested, a real round trip is not.
- **Long runs.** The longest real run took minutes. Hours with real agents, a laptop that sleeps, and
  projects of many gigabytes are untested.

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
