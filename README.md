# NEXUS

NEXUS lets independent AI coding agents continue each other's work. When one of them, say Codex, hits its
usage limit halfway through a task, another one, say Claude Code, picks the task up where it stopped,
without ever seeing the conversation.

An agent can vanish at any moment and cannot be asked for a summary then. So NEXUS keeps the state
itself: it saves the files while the agent works, runs the acceptance checks on exactly those files, and
gives the next agent a brief built from that evidence. Nobody judges their own work, nothing costs money
without your permission, and your repository only ever gains one new branch, after you accept the result.

It runs on your own machine and drives the official CLIs you are already signed in to.
How it works: [docs/architecture.md](docs/architecture.md). User guide in Russian:
[docs/guide.ru.md](docs/guide.ru.md). The interface is in Russian too.

![One objective in the dashboard: alpha stops after two of five checks, beta gets the work and finishes it](docs/dashboard.png)

*Two simulated agents. The limit of `alpha` ran out when 2 of 5 checks passed. `beta` finished the task, the
final check passed, and now the result waits for the user.*

## Quick start

You need Ubuntu 24.04, natively or in WSL2.

```bash
git clone https://github.com/IliyasNU/NEXUS.git
cd NEXUS
scripts/setup.sh
```

The script reports what is missing, asks before it uses sudo or downloads uv, and can be run again at any
time. The dashboard is built if Node.js 22 or newer is there. If the script installed uv, open a new
terminal. Then watch a handoff with simulated agents. It takes about 10 seconds, needs no account and does
not touch your projects:

```bash
uv run nexus demo
```

To work on a project of your own, sign in to at least one agent CLI, better two (`claude auth login`,
`codex login`), and run these in the NEXUS directory:

```bash
uv run nexus doctor                       # what is ready on this machine
uv run nexus agent detect                 # adds the CLIs that are installed and signed in
uv run nexus project add ~/code/my-app    # the repository is only read
uv run nexus serve                        # leave it running and open the link that it prints
```

Everything from here on can be done in the dashboard. The same from a second terminal:

```bash
uv run nexus submit my-app --title "Add a --version flag" --check "./my-app --version"
uv run nexus approvals                    # first the plan, later the result
uv run nexus report obj_…                 # the plan with its checks, and everything that happened
uv run nexus approve apr_…                # accepting the result adds the branch nexus/add-a-version-flag
```

This part uses the limits of your subscriptions. The guide shows how to write the plan and its checks
yourself, which gives better results than a title alone.

## What works, and how we know

| | Meaning |
|---|---|
| **Verified** | The real thing ran, or a test does it with real processes, git and database |
| **Contract-tested** | The vendor's real program, driven by a scripted model server. No real account was involved |
| **Experimental** | Written from the vendor's documentation, never run against the real program |
| **Simulated** | A scripted agent without a model |
| **Planned** | Not built |

| What | Status | Evidence |
|---|---|---|
| Handoff after a limit, a crash, a hang or a failure | Verified, with simulated agents | [test_handoff.py](tests/test_handoff.py), `nexus demo` |
| Survives `kill -9` between any two steps | Verified, with simulated agents | [test_recovery.py](tests/test_recovery.py) |
| Independent checks, reviewer is never an author | Verified, with simulated agents | [test_integrity.py](tests/test_integrity.py) |
| Parallel tasks, merge conflicts, re-check after merging | Verified, with simulated agents | [test_scheduling.py](tests/test_scheduling.py) |
| No paid usage without an authorised amount | Verified, with simulated agents | [test_spending.py](tests/test_spending.py) |
| Agents cannot read the NEXUS state (needs bubblewrap) | Verified | [test_isolation.py](tests/test_isolation.py), [test_contracts.py](tests/test_contracts.py) |
| SQLite, and PostgreSQL as an option | Verified: the whole suite runs on both | [ci.yml](.github/workflows/ci.yml) |
| HTTP API | Verified | [test_api.py](tests/test_api.py) |
| MCP server for agents that fetch their work | Verified; Claude Code as the client is contract-tested | [test_mcp.py](tests/test_mcp.py), [test_contracts.py](tests/test_contracts.py) |
| Bundles for ChatGPT dots, Claude Duet or a person | The exchange of files is verified. No run with dots or Duet is recorded | [test_bundle.py](tests/test_bundle.py), [test_api.py](tests/test_api.py) |
| Agent: Claude Code | Verified by hand on a subscription. The test needs `NEXUS_LIVE=1`, so CI skips it | [providers.md](docs/providers.md), [test_live.py](tests/test_live.py) |
| Agent: OpenAI Codex | Contract-tested | [test_contracts.py](tests/test_contracts.py) |
| Codex hits its limit and Claude Code finishes, and the other way round | Contract-tested | [test_contracts.py](tests/test_contracts.py) |
| Agent: Google Antigravity CLI | Experimental | [providers.md](docs/providers.md) |
| Agent: Gemini CLI | Experimental, no longer works with personal Google plans | [providers.md](docs/providers.md) |
| Agents `alpha` and `beta` in the demo | Simulated | [mock_cli.py](src/nexus/agents/mock_cli.py) |
| Dashboard | Verified in Chromium, with simulated agents | [dashboard.spec.ts](web/e2e/dashboard.spec.ts) |
| Checks in containers, notifications, remote collaborators | Planned | [ROADMAP.md](ROADMAP.md) |

## PostgreSQL instead of SQLite

One person on one machine does not need it ([ADR 0002](docs/adr/0002-sqlite-by-default-postgres-supported.md)).
With Docker installed, stop `nexus serve` and run:

```bash
(umask 077; mkdir -p ~/.nexus; echo "NEXUS_DB_PASSWORD=$(openssl rand -hex 24)" > ~/.nexus/postgres.env)
docker compose --env-file ~/.nexus/postgres.env up -d --wait
. ~/.nexus/postgres.env
export NEXUS_DATABASE_URL="postgresql://nexus:$NEXUS_DB_PASSWORD@127.0.0.1:5433/nexus"
uv run nexus doctor
```

Do the first line only once: the database keeps the password it was created with. The variable lasts as
long as the terminal. To make the choice permanent, also for MCP clients that start NEXUS themselves, put
it into the configuration file:

```bash
(umask 077; echo "database_url = \"$NEXUS_DATABASE_URL\"" >> ~/.nexus/nexus.toml)
```

Existing data is not moved from SQLite. The database listens on 127.0.0.1 only and has no default
password, because agents can reach that address and the approvals are stored there.

## Development

Rules and commands are in [AGENTS.md](AGENTS.md), decisions in [docs/adr](docs/adr/README.md), goals in
[ROADMAP.md](ROADMAP.md).

```bash
uv run pytest tests -n 4
uv run ruff format --check && uv run ruff check && uv run mypy
cd web && npm ci && npm run build && npm test
```

Tests of the real CLIs and of the sandbox are skipped where `codex`, `claude` or bubblewrap is missing.
CI has all three.
