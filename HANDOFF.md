# Handoff

For whoever continues NEXUS, person or agent. Rules and commands are in [AGENTS.md](AGENTS.md), what is done
and what is not in [PROJECT_STATE.md](PROJECT_STATE.md).

## Next steps

1. **Live check on the user's computer.** It needs WSL2 and signed-in accounts, so it cannot be done
   anywhere else:

   ```bash
   nexus doctor
   nexus demo --agent codex --agent claude-code
   ```

   The second command spends a little of both plans and names a file `evidence.md` at the end, which says what
   ran, in which versions and how it ended, without names, paths or keys. Then the reverse order, then
   `--agent antigravity` with one of them. Keep the files in `docs/evidence/` and raise the marks in
   [providers.md](docs/providers.md) and the [README](README.md). Expect to fix parsers: the Codex and
   Antigravity adapters have only seen scripted answers or none at all. On that occasion look at
   `nexus start`, `open` and `autostart` under Windows 11 as well. CI knows only Windows Server
   ([ADR 0009](docs/adr/0009-one-package-one-installer.md)).
2. The list under "Next" in the [ROADMAP](ROADMAP.md).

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
