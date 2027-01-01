# NEXUS 2: contract between the parts

Version 2. Three agents build against this text at the same time. Only the owner of the core changes it, after the user
has agreed. Unknown fields and unknown event types are ignored, never an error.

```
window (app/desktop, app/web) --HTTP + SSE--> service (nexus2.core) --Python--> adapters --pipe--> host --stdio--> CLI
```

- **Service**: one per user, Python 3.12, FastAPI, SQLite. It outlives the window.
- **Host**: one small process per running session (`nexus2.host`). It owns the CLI inside a Job Object, writes what the CLI
  says to a file and takes commands through a named pipe. It outlives the service, which finds it again after a restart.
- **Window**: C# with WebView2, shows what the service serves. Closing it stops nothing.

Data lives in `%LOCALAPPDATA%\NEXUS2`. Ids are opaque strings, times are UTC ISO 8601, texts are UTF-8.

## Starting and keys

The window starts `nexus2-service.exe --parent-window` and reads one JSON line from its stdout:
`{"port": 50123, "key": "…", "user_key": "…", "version": "2.0.0"}`. If a service runs already, the new process gets both
keys from it through a pipe that only this user can open, prints them and exits.

- `key` goes into `Authorization: Bearer` of every request under `/api/`.
- `user_key` goes into `X-User-Key` and is needed in addition for what only the user may do: answering permissions,
  trusting a project, undo, settings. It is never written to a file, a log, an environment variable or a page address.
  The window hands both keys to the page through the WebView2 bridge.
- The service listens on `127.0.0.1` with a random port and refuses a foreign `Host` or `Origin`.

## API

Errors: `{"error": {"code": "…", "message": "по-русски"}}` with a fitting status.

| Call | Meaning |
|---|---|
| `GET /api/state` | `{projects, chats, agents, limits, service}` for the first screen |
| `POST /api/projects` `{path}` | Open a folder. It starts untrusted |
| `POST /api/projects/{id}/trust` * | Nothing of a project is executed or read as settings before this |
| `POST /api/chats` `{project_id, agent}` | New chat |
| `PATCH /api/chats/{id}` `{title?, agent?, archived?, auto_continue?}` | `auto_continue`: `{on, share}`, `share` is the part of the other subscription it may use, 0.5 at first |
| `DELETE /api/chats/{id}`, `POST /api/chats/{id}/restore` | Into the bin for 30 days, and back |
| `GET /api/chats/{id}/events?before=&limit=` | The journal backwards, for long chats |
| `POST /api/chats/{id}/messages` `{client_id, text, mode}` | `mode`: `now` or `queue`. The same `client_id` twice is one message. Answers `{message_id, state}` |
| `DELETE /api/chats/{id}/messages/{message_id}` | Only while it is queued |
| `POST /api/chats/{id}/stop` | The turn and every process of it. Queued messages stay and wait |
| `POST /api/permissions/{id}` `{answer, note?}` * | `answer`: `once`, `project` or `no`. `note` goes to the agent |
| `GET /api/chats/{id}/changes?turn=` | Changed files with diffs |
| `POST /api/chats/{id}/undo` `{turn_id, skip_conflicts?}` * | Without `skip_conflicts`, files the user has edited since are reported with 409 and nothing changes |
| `GET /api/chats/{id}/handoff?to=` | The card before switching |
| `POST /api/chats/{id}/switch` `{to, card}` | Go on with another agent and the card the user has seen |
| `GET /api/stream?after=` | Server-sent events of all chats, `id` is the global `seq`. Resumes without gaps |

\* needs `X-User-Key`.

## Events

The journal is append-only, and the window is built from it alone. Every event is
`{seq, chat_id, turn_id, at, type, data}`.

| Type | Data |
|---|---|
| `message.added` | `message_id, client_id, text, mode` |
| `message.state` | `message_id, state` (`queued`, `delivered`, `failed`, `removed`), `how?` (`steered`, `next_turn`, `after_stop`), `reason?` |
| `turn.started` | `agent, model?` |
| `turn.status` | `status`: `thinking`, `command`, `network`, `permission`, `limit`, and `text` in Russian |
| `text.delta`, `text.done` | `block_id, text`. `text.done` carries the whole text; deltas are not kept |
| `tool.started`, `tool.finished` | `tool_id, kind` (`read`, `edit`, `command`, `search`, `other`), `title, detail?, ok?, output?` |
| `file.changed` | `path, added, deleted` |
| `permission.asked` | `permission_id, agent, action, target, reason, risk` (`delete`, `outside`, `network`, `install`, `money`, `unknown`) |
| `permission.answered` | `permission_id, answer, by` (`user` or `rule`) |
| `limits.changed` | `agent, windows: [{group_id, group, window, used, resets_at}]`, see below |
| `limit.reached` | `agent, resets_at?` |
| `turn.finished` | `outcome` (`completed`, `stopped`, `failed`, `limit`, `interrupted`), `summary, files, checks: [{command, ok}], unverified: [], tokens?: {agent, nexus}` |
| `agent.switched` | `from, to, card, not_transferred: []` |
| `undo.done` | `turn_id, files, skipped` |
| `notice` | `level` (`info`, `warning`, `error`), `text` |

**Limits.** A window is identified by `group_id` and `window` together, so that equal names of different groups of models
never merge. `group_id` comes from the program, or is `default` if it knows only one group. `group` is a name for people.
`window` is `five_hour`, `seven_day` or the name the program uses. `used` is the spent share from 0 to 1, whatever the
program reports (remaining shares and percentages are converted by the adapter). What is unknown is `null`, never 0.

## Handoff card

`{goal, done: [], files: [], decisions: [], failed_attempts: [], next_step, not_transferred: [], tokens}`. The core keeps it
up to date from the journal during the work, without asking a model, and it stays below 8,000 tokens.

## Adapters

`nexus2.adapters.open(agent, ...)` returns a session. The core knows nothing else about a CLI.

```python
class Session(Protocol):
    native_id: str | None                       # the session of the CLI, for `resume`
    async def send(self, text: str, mode: Literal["now", "queue"]) -> Literal["steered", "next_turn", "after_stop"]: ...
    async def stop(self) -> None: ...            # returns when no process of the turn is left
    async def answer(self, permission_id: str, allow: bool, note: str = "") -> None: ...
    def events(self, after: int = 0) -> AsyncIterator[AdapterEvent]: ...   # `{n, at, type, data}`, only those with n > after
    async def close(self) -> None: ...

async def open(agent: str, cwd: Path, run_dir: Path, *, resume: str | None = None, model: str | None = None) -> Session: ...
async def reattach(run_dir: Path) -> Session | None: ...    # after a restart of the service
async def probe(agent: str) -> Probe: ...                   # installed, version, signed in with a subscription, what is missing
async def limits(agent: str) -> list[Window] | None: ...    # from the official program only
```

- `n` is the counter of the host: it starts at 1 in every `run_dir`, grows by one and is stored with the event before
  anybody sees it. It is not the `seq` of the journal. The core stores the last `n` of a run in the same transaction as
  the journal entries made from it, and after a restart goes on with `events(after=n)`. So nothing is lost or doubled.
- An adapter reports a request for permission and waits. It never decides. It fills in `risk` and `target`, using
  `nexus2.host.paths`, which compares final paths. The core applies the rules and asks the user.
- **What is asked.** Deleting, leaving the project, sending something out, installing, money, and every command whose
  effect is not clear: these wait until the user has answered. Reading, editing inside the project by the tools for files,
  and commands on a short list that only read or that the user has allowed for this project: these do not ask. On an
  ordinary task that makes two questions at most. This is no complete protection, and no text says that it is.
- **A message in the middle of the work.** `Probe.steer` says what the program can do: `native` (takes it at the next
  step), `after_turn` (only when it has finished) or `none`. `send(mode="now")` never falls back in silence. Without
  `native` it raises `CannotSteer`, the message stays with the user, and the window offers two buttons: put it in the
  queue, or stop and go on with it. What is the default is decided after the probe.
- Queued messages belong to the core. It sends the next one when a turn has finished.

`app/fake/` has programs that behave like `claude` and `codex` from a script: answer, take a message in between, ask for
permission, hang, crash, hit the limit, leave a child process behind. The other parts use them for their tests.

## Layout and order

The core brings `app/service/pyproject.toml` (package `nexus2`) and a `FakeSession`, so that it does not wait for the
adapters. The window starts with a small mock of this API of its own. The branches meet in `agent/nexus-2` after the
first round, merged by the core: first agents, then window.
