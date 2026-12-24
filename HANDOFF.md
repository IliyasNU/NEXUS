# Handoff

For whoever continues NEXUS, person or agent. Rules and commands are in [AGENTS.md](AGENTS.md), what is done
and what is not in [PROJECT_STATE.md](PROJECT_STATE.md).

## Next steps

What is left are things that nobody could check without the user's computer and accounts, and a last look by somebody
new. These are three parts. They can run at the same time, because each has files of its own. Whoever finds something
in the files of another part writes it into the report and does not change it. Texts may be added to
`messages.ru.json` by everybody.

### Part 1: two real accounts, and Windows 11

In Ubuntu on the user's computer, with Codex and Claude Code signed in. Branch `agent/live`.

1. `nexus doctor`: both programs are ready and the sandbox works.
2. `nexus demo --agent codex --agent claude-code --yes`, then the other order. If `agy` is signed in, also once with
   `antigravity` first and once with it second. Each spends a little of both plans. It is good if the objective ends
   as `accepted`, the second agent finishes what the first one left, and tokens and limits are what the programs say
   themselves. The last lines name `evidence.md` and `report.md`. The raw output is in `home/runs/`.
3. What only the user can do, so ask: close every window of Ubuntu for two minutes while NEXUS runs, and see whether
   the page still answers; `nexus autostart on`, restart Windows, and see whether it is there again.
4. Put `evidence.md` of each run into `docs/evidence/` and raise the marks in [providers.md](docs/providers.md) and in
   the [README](README.md) for exactly what was seen.

Expect to fix parsers: the adapters for Codex and Antigravity have only seen scripted answers or none at all. Cut the
output that was not understood down to the lines that matter, take out everything personal, and make a test of it in
[test_adapters.py](tests/test_adapters.py) before the fix.

Its files: `src/nexus/agents/`, `src/nexus/background.py`, `src/nexus/demo/`, `tests/test_{adapters,contracts,daemon,demo,windows}.py`,
`docs/providers.md`, `docs/evidence/`, the table of the README.

### Part 2: real work

On the same computer, once part 1 has seen both accounts work. Branch `agent/real-work`.

Use NEXUS as its user does, in a new project (`nexus project add ~/nexus-trial --new`), never in one of the user's own.
Three objectives: one with a plan and checks of your own, one with nothing but a title so that an agent plans it, and
one with three tasks that run at the same time and change the same file. One agent writes, the other reviews. On the
way, break it: `nexus drill run_…`, pause and resume, `nexus restart`, a result that is sent back with a wish.

Look at what tests cannot tell. Does `nexus brief run_…` give the second agent what it needs, or does it start from
the beginning? Do reviews find what matters? Is the plan of an agent one that a person would accept? How much of the
limits goes into the overhead of NEXUS?

Its files: `src/nexus/engine/`, `src/nexus/{service,plan,git,isolation}.py`, `src/nexus/runner/`, and their tests.

### Part 3: fresh eyes

Anywhere, without accounts, with simulated agents only. Branch `agent/fresh-eyes`.

The last changes before 1.0 have been read by nobody but their author: `git diff a554202 v1.0.0`. Every review before
found something. Then use the dashboard (`web/e2e/stage.py`, see [AGENTS.md](AGENTS.md)) with the keyboard alone, in
the light theme and in windows of 390, 1024 and 1440 pixels, and follow the [guide](docs/guide.ru.md) word by word.

Its files: `web/`, `src/nexus/{queries,messages,cli,report}.py`, `src/nexus/messages.ru.json`, `src/nexus/api/`,
`scripts/`, `docs/guide.ru.md`, and their tests.

### Afterwards

Merge the three branches one after the other into `main`, run everything after each, write the section `## 1.0.1` of
the [CHANGELOG](CHANGELOG.md) and release as described in [AGENTS.md](AGENTS.md). Merging into `main` and pushing a
tag need the user's consent. After that comes the list under "Next" in the [ROADMAP](ROADMAP.md).

## Worth knowing

Things that cost time and are not obvious from the code:

- **Codex** cannot run commands inside our sandbox unless nested user namespaces are allowed, and it does not
  fail then: it just changes nothing. `scripts/setup.sh` tests for it.
- **The simulated agents** are real processes and get the real sandbox, wherever bubblewrap works.
- **Codex** signs the user out if `forced_login_method` does not match. Never pass it.
- **Antigravity** keeps its sign-in in the system keyring, and the sandbox hides the way there. If its runs
  end with a sign-in error although `agy` itself works, see [providers.md](docs/providers.md).
- **Claude Code** guards its own settings files. A test that wants to see the sandbox at work has to get past
  that first, or it proves nothing.
- **Claude Code** reports `subtype: "success"` for a run that died at the limit. Only `is_error` counts.
- **Handoffs in tests** need checks that fail before the work and pass after it. An agent that leaves everything
  passing is not followed by a second one, on purpose.
- **Threads.** Work on a run happens beside the loop (`Engine._beside`), so two runs can use the hub at the same
  time, and a row may be older than the transaction that uses it. Every change reads what it depends on again.
- **SQLite** needs a Linux file system. On `/mnt/c` its locks do not work.
- **The dashboard** has no state of its own. If a page shows something wrong, look at
  [queries.py](src/nexus/queries.py) first.
- CSS modules rename classes. A global one inside of them has to be written `:global(.input)`.
