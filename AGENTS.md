# Working on NEXUS

Rules for anyone who changes this repository, person or agent. Read [ROADMAP.md](ROADMAP.md) for
the goals, [docs/adr](docs/adr/README.md) for why things are the way they are, and
[docs/providers.md](docs/providers.md) before touching an adapter.

NEXUS lets independent AI coding agents continue each other's work. The part that must never
break is continuity: an agent can vanish at any moment, and the next one gets a packet built from
evidence (files, diff, check results, decisions), never from the lost conversation.

## Map

| Path | What it does |
|---|---|
| `src/nexus/service.py` | Every command that changes something. CLI, API and MCP server all go through it |
| `src/nexus/engine/engine.py` | The loop: each tick moves tasks and objectives one durable step forward |
| `src/nexus/engine/runs.py` | Life of a single run: start, follow, checkpoint, stop, close |
| `src/nexus/engine/handoff.py` | Builds and renders the handoff packet, places check files |
| `src/nexus/engine/{states,selection,prompts,verify_worker}.py` | State machines, choice of agent, review and plan prompts, the independent check |
| `src/nexus/chats.py`, `src/nexus/engine/chat.py` | Conversations: commands and brief, and the life of an answer. Apart from objectives (ADR 0010) |
| `src/nexus/runner/` | Detached supervisor per process. It outlives the daemon |
| `src/nexus/agents/` | One adapter per CLI. `base.py` is the contract, `mock_cli.py` a scripted agent |
| `src/nexus/background.py`, `scripts/`, `hatch_build.py` | Start and stop without a terminal, installer, package with the dashboard |
| `src/nexus/{db,git,isolation,bundle,plan}.py` | Storage, private git hub, sandbox, zip and patch exchange, plan format |
| `src/nexus/queries.py`, `api/`, `mcp_server.py`, `cli.py`, `daemon.py` | Read models and everything that faces a user or a client |
| `src/nexus/messages.ru.json` | Every state, event, reason and error in Russian. The dashboard reads the same file |
| `web/` | Dashboard, a static Next.js export. Its own texts are in `strings/ru.ts`, everything else comes from the API |
| `docs/nexus-2/` | The next version, a chat for Windows: requirements, rules for the agents that build it, contract between its parts |
| `tests/lab.py`, `tests/fake_models.py` | A whole NEXUS in a temporary directory; a scripted model server for real CLIs |

## Commands

```bash
uv sync
uv run pytest tests -n 4                  # everything, 1 to 2 minutes on 4 cores
uv run ruff format && uv run ruff check && uv run mypy
uv run nexus demo                         # the reference scenario with simulated agents, 10 seconds
cd web && npm ci && npm run build         # the dashboard; `nexus serve` then serves web/out
cd web && npm test                        # clicks through the built dashboard in a browser, 1 minute
uv run python tests/soak.py 60            # an hour of trouble: after changes to the engine or the runner
scripts/release.sh                        # builds what a release consists of into dist/
```

`scripts/setup.sh` also puts a command `nexus` into `~/.local/bin` that runs this clone from everywhere.
`tests/wsl.ps1` tries NEXUS on a real Windows with WSL2. It is for CI only, because it shuts WSL down.
A release: raise `__version__`, add its section to [CHANGELOG.md](CHANGELOG.md), push, wait for CI, then make
the tag `v1.2.3`, with git or on the page for new releases. CI builds, installs and tries the package and publishes
exactly those files, some ten minutes later.

`uv run python web/e2e/stage.py DIRECTORY PORT` serves a NEXUS with simulated agents in many states, to look at
the pages. The first browser test needs `npx playwright install chromium`.

`NEXUS_TEST_POSTGRES=postgresql://…` runs the suite on PostgreSQL. `NEXUS_LIVE=1` adds the tests
that spend real subscription quota: only when the user has agreed to it.

## Rules that must hold

1. **Nobody judges their own work.** Verdicts come from `verify_worker` on a clean export with the
   original check files. A reviewer never wrote part of the task. The MCP server and everything
   else an agent can reach has no operation that approves, spends or changes settings.
2. **The process can die between any two effects.** Every step has to be repeatable. When you add a
   durable effect, add its name to `faults.POINTS`; `tests/test_recovery.py` then kills the daemon there.
3. **State changes and their events share one transaction.** Use `move_task`, `move_objective` and
   `tx.event` inside `store.write()`.
4. **The user's repository is only read.** The single exception is the new branch
   `nexus/<name>` after the user has accepted a result.
5. **No money without an authorised amount.** Variables that switch a CLI to metered billing never
   reach a subscription run.
6. **No claim without evidence.** `docs/providers.md` marks what was run, what was read and what is
   unknown. Simulated numbers are labelled as simulated wherever they appear.

## Conventions

- Code, comments, commit messages and documentation are English. What the user reads is Russian.
- Raise `NexusError("Agent {id} exists already", id=…)`, not an f-string: the template is the key
  of the Russian text in `messages.ru.json`. `tests/test_messages.py` fails if a text is missing.
- Tests check behaviour with real processes and real git. Wait for a condition, never for a fixed time.
  A failing test is a finding: do not skip, loosen or delete it to get a green run.
- Prefer fewer lines and no new dependency. Comments explain why, not what.
- A decision that is hard to reverse gets a record in `docs/adr`.

## Boundaries

- This repository is public. No tokens, e-mail addresses, user names, home paths or raw provider logs.
- Do not read or change other projects on the machine. Tests use fixture repositories only.
- Use the signed-in official CLIs as they are. Never sign accounts in or out, and never work around a limit.
