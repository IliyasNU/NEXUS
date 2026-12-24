# Architecture

One idea carries the design: **an agent is replaceable, the state is not.** Agents get a directory and a
brief, and whatever they leave behind is checked. Everything else belongs to NEXUS. The reasons are in the
[decision records](adr/README.md); this page shows how the parts fit together.

## How a task moves from agent A to agent B

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent A
    participant N as NEXUS
    participant H as Private git hub
    participant V as Verifier
    participant B as Agent B

    N->>A: new workspace and brief
    loop every 30 seconds while A works
        N->>H: checkpoint of the files, with A's progress notes
    end
    A--xN: limit reached, crash, timeout or pause
    N->>H: last checkpoint
    N->>V: check exactly this commit
    V->>H: clean export
    V-->>N: 2 of 5 criteria pass
    Note over N: packet = facts (files, diff, check results)<br/>+ claims (A's notes, marked as unverified)<br/>+ decisions of the project
    N->>H: new workspace from the checkpoint
    N->>B: workspace and brief: 2 pass, 3 remain
    B-->>N: reports that it is done
    N->>V: check B's commit, original check files
    V-->>N: 5 of 5 criteria pass
    Note over N: review by an agent that wrote no part of it,<br/>if the task asks for one, then merge
```

- **A is never asked for anything at the end.** The checkpoints and the notes in `.nexus/PROGRESS.md` were
  collected while it worked ([ADR 0001](adr/0001-context-is-rebuilt-not-transferred.md)).
- **What remains is computed** from the failing checks, not taken from A's notes. If everything passes
  already, no second agent is started.
- **B never works in A's directory**, so a leftover process of A cannot disturb it.
- If nothing changed or the task has no checks, the verification in the middle is left out. Criteria are
  then marked as not checked.
- The same path is used when B is an MCP client or a person with a bundle. Only the transport differs.

Evidence: `test_second_agent_finishes_what_the_first_one_started`,
`test_work_survives_every_kind_of_ending` and `test_without_the_packet_the_second_agent_fails` in
[test_handoff.py](../tests/test_handoff.py), and with the real programs
`test_codex_runs_out_of_quota_and_claude_code_finishes` in [test_contracts.py](../tests/test_contracts.py).

## Parts

| Part | Job | Code |
|---|---|---|
| Commands | The only place that accepts a request. CLI, API and MCP server call the same functions, and what only a human may do is refused here | [service.py](../src/nexus/service.py) |
| Engine | A loop. Each tick moves tasks and objectives one durable step forward | [engine.py](../src/nexus/engine/engine.py) |
| Runs | Starts a process, follows its output, takes checkpoints, records how it ended | [runs.py](../src/nexus/engine/runs.py) |
| Supervisor | One small process per run. It outlives the daemon, so a restart does not interrupt agents | [shim.py](../src/nexus/runner/shim.py) |
| Handoff | Builds the packet and the brief | [handoff.py](../src/nexus/engine/handoff.py) |
| Verifier | A separate process. It exports the commit, puts the original check files in place and runs the checks | [verify_worker.py](../src/nexus/engine/verify_worker.py) |
| Selection | Hard rules exclude agents, then the user's priority decides, then a score. The evaluation is stored | [selection.py](../src/nexus/engine/selection.py) |
| Adapters | One per CLI: command line, output parser, sign-in check | [agents/](../src/nexus/agents) |
| Sandbox | Hides the NEXUS home, credentials and the sign-ins of other agents, if bubblewrap works | [isolation.py](../src/nexus/isolation.py) |

`nexus serve` is one process with the engine, the health checks, the API and the static dashboard.
`nexus start` runs it without a terminal ([background.py](../src/nexus/background.py)). The CLI and MCP servers
are processes of their own that write to the same database. The engine notices their changes on its next tick.

What a tick begins for a run happens in a thread, one per run at a time. Git needs seconds to write the files
of a large repository, and a pause or another agent's limit must not wait for that. Commands and threads do not
disturb each other because every change is one transaction that looks at the current state first.

## Adding an agent

Most tools need no code. Anything that speaks MCP uses the adapter `mcp` and fetches its own work, and for
everything else there is `manual` with a bundle. An adapter of its own pays off for a CLI with a headless mode:

1. Subclass `Adapter` from [base.py](../src/nexus/agents/base.py) in a new file: `launch` builds the command line,
   `parse` turns lines of output into events, `probe` says whether the program is installed and signed in. What
   may cost money goes into `BILLING_ENV`. Add the class to [registry.py](../src/nexus/agents/registry.py).
2. Test `parse` with output captured from the real program, above all what it prints at its usage limit
   ([test_adapters.py](../tests/test_adapters.py)).
3. If the program can be pointed at another server, let the real one work against a scripted model
   ([test_contracts.py](../tests/test_contracts.py), [fake_models.py](../tests/fake_models.py)).
4. Add a column to [providers.md](providers.md), with the evidence for every claim, and set
   `capabilities.status` to what has been shown, not to what is expected.

Selection, handoff, checks and the dashboard need no change.

## States

A task normally goes `draft → pending → ready → running → verifying → reviewing → integrating → done`.
`verifying` is skipped without checks and `reviewing` when no review is needed. Every interruption leads
back to `ready`. `blocked` means that a human has to look. An objective goes `planning → plan_review →
active → verifying → acceptance → accepted`. All allowed moves are listed in
[states.py](../src/nexus/engine/states.py), and each is stored in one transaction with its event.

There is no recovery procedure. Every step is recorded before it is done and can be repeated, so after a
crash the next tick simply continues. [test_recovery.py](../tests/test_recovery.py) kills the daemon at every
point named in [faults.py](../src/nexus/faults.py).

## Where things are

Everything lives in `~/.nexus`, or in `NEXUS_HOME`:

| Path | Content |
|---|---|
| `nexus.db` | State and history, unless `NEXUS_DATABASE_URL` points to PostgreSQL |
| `nexus.toml` | Settings, optional. Names and defaults are in [config.py](../src/nexus/config.py); a variable such as `NEXUS_PORT` wins |
| `token` | The user's key to the API |
| `agents/` | Sign-ins that agents have for themselves, after `nexus agent login` |
| `serve.log`, `serve.sh` | Warnings of the daemon, and the script that starts it in the background |
| `hubs/` | One private bare git repository per project, with all checkpoints |
| `workspaces/` | A disposable directory per run. An unfinished task keeps that of its last run |
| `runs/` | Exchange files and raw output of every process, deleted after 90 days |
| `assets/` | The original check files |

The user's repository is read when an objective is created. The only write is one new branch after
acceptance: `test_publish_adds_a_branch_and_nothing_else` in [test_git.py](../tests/test_git.py).

## What is trusted

The human is whoever holds the token or can use the CLI. Agents, their notes, their patches and the text
they return are untrusted input. The sandbox stops mistakes and curiosity, not hostile software: the
network stays open. Without bubblewrap the rules hold against mistakes only
([ADR 0005](adr/0005-separation-of-duties.md)). `nexus doctor` says which case applies.
