# Handoff

For whoever continues NEXUS, person or agent. Rules and commands are in [AGENTS.md](AGENTS.md), what is done
and what is not in [PROJECT_STATE.md](PROJECT_STATE.md).

## Next steps

What nobody could check so far, in the order of its value. [PROJECT_STATE.md](PROJECT_STATE.md) says what is missing and why.

1. **A real limit.** When a subscription runs out during work, keep what the program printed (`~/.nexus/runs/run_…`), take
   out everything personal and make a test of it in [test_adapters.py](tests/test_adapters.py). It is the only way to
   know that the refusal and its time are read correctly.
2. **Real work** in a project of its own: an objective that an agent plans, one with tasks that collide, a review by the
   other agent. Does `nexus brief run_…` give the second agent what it needs? Do reviews find what matters?
3. **Windows 11**: close every window of Ubuntu for two minutes and see whether the page still answers. Then
   `nexus autostart on`, and restart.
4. **Antigravity**: `nexus demo --agent antigravity --agent claude-code --yes`, then the other order. Expect to fix the
   parser, which has never seen the program.

Records of real runs go to [docs/evidence](docs/evidence/), and marks in [providers.md](docs/providers.md) and the
[README](README.md) are raised for exactly what was seen. After that comes the list under "Next" in the
[ROADMAP](ROADMAP.md).

## Worth knowing

Things that cost time and are not obvious from the code:

- **Codex** cannot run commands inside our sandbox unless nested user namespaces are allowed, and it does not
  fail then: it just changes nothing. `scripts/setup.sh` tests for it.
- **The simulated agents** are real processes and get the real sandbox, wherever bubblewrap works.
- **Times** are UTC texts everywhere, and are compared as texts. The app server of Codex sends seconds, and one number among
  them stopped all scheduling until 1.0. Convert in the adapter.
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
