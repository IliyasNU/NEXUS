# NEXUS 2: contract between the parts

Version 4. Three agents have built against this text, one finishes it. It is changed only in the branch
`claude/happy-shannon-p2ll67`, after the user has agreed, and everybody merges it from there. Unknown fields and unknown
event types are ignored, never an error.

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
- `user_key` goes into `X-User-Key` and is needed in addition for what only the user may do, marked * below. It is never
  written to a file, a log, an environment variable or a page address. The window hands both keys to the page through the
  WebView2 bridge.
- The service listens on `127.0.0.1` with a random port and refuses a foreign `Host` or `Origin`.
- **Agents must not get `user_key`.** They run as the same Windows user and could start the service themselves. So the job
  of an agent has a name that begins with `Local\NEXUS2-agent-`, processes cannot break away from it, and the service hands
  out keys to no process that is in such a job or descends from one. This is a hurdle, not a wall, and is listed among the
  known limits.

The page gets its keys over the bridge only. The handshake of the mock server is not part of a release build.

**Pages.** The service serves the built window from `--web DIRECTORY`, by default `web` next to its own executable. `/` and
the static files need no key and carry a strict Content-Security-Policy: no foreign addresses, no inline scripts. If the
service cannot start, the window shows a page of its own from `app/desktop/`.

## API

Errors: `{"error": {"code": "…", "message": "по-русски", "details"?: {…}}}` with a fitting status.

| Call | Meaning |
|---|---|
| `GET /api/state` | `{projects, chats, agents, settings, service: {version, seq}}`. `seq` is the newest event: the stream goes on from there |
| `POST /api/projects` `{path}` | Open a folder. It starts untrusted |
| `POST /api/projects/{id}/trust` * | Nothing of a project is executed or read as settings before this |
| `POST /api/chats` `{project_id, agent}` | New chat |
| `PATCH /api/chats/{id}` `{title?, archived?, agent?}` | `agent` only while the chat has no message, otherwise 409 `use_switch` |
| `PUT /api/chats/{id}/auto-continue` `{on, share}` * | See "At the limit" |
| `DELETE /api/chats/{id}`, `POST /api/chats/{id}/restore` | Into the bin for 30 days, and back |
| `GET /api/chats/{id}/events?before=&limit=` | `{events, has_more}`: the newest `limit` (100) events with `seq < before`, oldest first. Without `before`, the end of the chat |
| `POST /api/chats/{id}/messages` `{client_id, text, mode}` | `mode`: `now` or `queue`. The same `client_id` twice is one message. Answers `{message_id, state}`, or 409 `cannot_steer`, and then nothing is stored |
| `DELETE /api/chats/{id}/messages/{message_id}` | Only while it is queued |
| `POST /api/chats/{id}/stop` | The turn and every process of it. Answers when the turn has ended, so that the next message with `now` begins a new one. Queued messages stay and wait |
| `POST /api/chats/{id}/continue` | Go on with the queue after a stop, a failure or a reset of the limit |
| `POST /api/permissions/{id}` `{answer, note?}` * | `answer`: `once`, `project` or `no`. `note` goes to the agent. `project` is refused with 409 `only_once` for `delete`, `outside`, `install` and `money`, and the window does not offer it there |
| `GET /api/chats/{id}/changes?turn=` | `{turn_id, files: [{path, old_path?, status, added, deleted, binary, diff, cut}]}`. `status`: `added`, `modified`, `deleted`, `renamed`. `cut`: the diff is longer than what is sent |
| `POST /api/chats/{id}/undo` `{turn_id, skip_conflicts?}` * | Files the user has edited since: 409 `edited_since` with `details.files: [path]`, and nothing changes. With `skip_conflicts` only these stay as they are |
| `GET /api/chats/{id}/handoff?to=` | The card before switching |
| `POST /api/chats/{id}/switch` `{to, card}` * | Go on with another agent and the card the user has seen and may have edited |
| `POST /api/agents/check` | Look again at what is installed and signed in |
| `GET /api/settings`, `PATCH /api/settings` * | `{check_updates, theme, …}` |
| `GET /api/stream?after=` | Server-sent events of all chats, `id` is the global `seq`. Read with `fetch`, because `EventSource` cannot send the key |

\* needs `X-User-Key`.

**Objects.** `chat`: `{id, project_id, title, agent, state, waits_for?, archived, deleted_at, purge_at, updated_at,
auto_continue}`, chats in the bin included. `state`: `idle`, `working`, `asking` (a request for permission is open), `waiting` (for the folder), `limit`. `project`: `{id, name, path,
trusted}`. `agent`: `{id, title, installed, version, signed_in, missing: [code], steer, limits}`. Installing what is
missing is not part of the service, see "Repairs".

## Events

The journal is append-only, and the window is built from it alone. A message that was steered
stands where it was sent, inside of the running turn. Every event is
`{seq, chat_id, turn_id, at, type, data}`. `chat_id` and `turn_id` may be `null`.

| Type | Data |
|---|---|
| `project.changed`, `chat.changed` | The whole object as above: created, renamed, trusted, moved to the bin, restored, waiting |
| `message.added` | `message_id, client_id, text, mode` |
| `message.state` | `message_id, state` (`queued`, `delivered`, `failed`, `removed`), `how?` (`steered`, `next_turn`, `after_stop`), `reason?, code?` (`cannot_steer`) |
| `turn.started` | `agent, model?` |
| `turn.status` | `status`: `thinking`, `command`, `network`, `permission`, `limit`, and `text` in Russian |
| `text.delta`, `text.snapshot` | `block_id, text`. Not in the journal, without `seq`. After a new connection, `text.snapshot` brings the whole block that is being written |
| `text.done` | `block_id, text`: the whole text |
| `plan.updated` | `items: [{text, state}]`, `state`: `pending`, `active`, `done`. The list the agent keeps for itself, if its program reports one |
| `tool.started` | `tool_id, kind` (`read`, `edit`, `command`, `search`, `other`), `title, command?, cwd?, paths?` |
| `tool.finished` | `tool_id, ok, exit_code?, output?` |
| `file.changed` | `path, added, deleted` |
| `permission.asked` | `permission_id, agent, action, command?, cwd?, paths: [], reason, risk` (`delete`, `outside`, `network`, `install`, `money`, `unknown`) |
| `permission.answered` | `permission_id, answer, by` (`user` or `rule`) |
| `limits.changed` | `agent, windows: [{group_id, group, window, used, resets_at}]`, see below |
| `limit.reached` | `agent, resets_at?` |
| `turn.finished` | `outcome` (`completed`, `stopped`, `failed`, `limit`, `interrupted`), `summary, files, checks: [{command, exit_code}], unverified: [], tokens?: {agent, nexus}` |
| `agent.switched` | `from, to, card, not_transferred: [], by` (`user` or `auto`) |
| `undo.done` | `turn_id, files, skipped` |
| `notice` | `level` (`info`, `warning`, `error`), `code?` (`unpushed`, `api_key`, …), `text` |

**Limits.** A window is identified by `group_id` and `window` together, so that equal names of different groups of models
never merge. `group_id` comes from the program, or is `default` if it knows only one group. `group` is a name for people.
`window` is `five_hour`, `seven_day` or the name the program uses. `used` is the spent share from 0 to 1, whatever the
program reports (remaining shares and percentages are converted by the adapter). What is unknown is `null`, never 0.

## Rules of the core

- **One work per folder.** While a turn runs in a folder, a chat in the same folder, in one above or below it waits, with
  `waits_for` naming the other chat. Otherwise nobody could tell whose change an undo has to take back.
- **What is asked.** Deleting, leaving the project, sending something out, installing, money, and every command whose
  effect is not clear. Not asked: reading, editing inside the project with the tools for files, commands that only read,
  and, in a trusted project, its own commands for building and testing. If the agent has changed the file that defines such
  a command (`package.json`, `Makefile`, `pyproject.toml` and the like) in this chat, it is asked again once. On an
  ordinary task that makes two questions at most. This is no complete protection, and no text says that it is.
- **Undo.** The snapshot before a turn lies in `%LOCALAPPDATA%\NEXUS2`, readable for this user only, and goes after 30
  days. It contains ignored files such as `.env` too, because an agent can damage them as well. Left out are folders that
  can be made again (`node_modules`, `.venv`, build output) and files above 50 MB, and the window says so.
- **At the limit.** The user is asked. With `auto-continue` the core switches by itself, until a window of the other
  subscription has grown by `share` (0.5: 50 points) since the switch. If that program does not report its limits, the core
  does not go on by itself.
- **Reminder about GitHub.** If commits are not pushed: once per chat, with its first message, and once a day per project
  at most.

## Handoff card

`{goal, instructions: [], plan: [{text, state}], files: [], checks: [], failed_attempts: [], agent_notes: [], next_step,
not_transferred: [], tokens}`. The core keeps it up to date from the journal during the work, without asking a model, and it
stays below 8,000 tokens. `instructions` are the words of the user. `agent_notes` and `plan` are what the agent said about
its work, and the card calls them unverified. `next_step` is the first open item of the plan, otherwise empty: the user or
the next agent fills it in.

## Adapters

`nexus2.adapters.open(agent, ...)` returns a session. The core knows nothing else about a CLI.

```python
class Session(Protocol):
    native_id: str | None  # the session of the CLI, for `resume`

    async def send(
        self, text: str, mode: Literal["now", "queue"], *, message_id: str, turn_id: str
    ) -> Literal["steered", "next_turn", "after_stop"]: ...
    async def stop(self) -> None: ...  # returns when no process of the turn is left
    async def answer(self, permission_id: str, allow: bool, note: str = "") -> None: ...
    def events(
        self, after: int = 0
    ) -> AsyncIterator[AdapterEvent]: ...  # `{n, at, type, data}`, only those with n > after
    async def close(self) -> None: ...


async def open(
    agent: str, cwd: Path, run_dir: Path, *, resume: str | None = None, model: str | None = None
) -> Session: ...
async def reattach(run_dir: Path) -> Session | None: ...  # after a restart of the service
async def probe(agent: str) -> Probe: ...  # installed, version, signed in with a subscription, missing, steer
async def limits(agent: str) -> list[Window] | None: ...  # from the official program only
```

- **Nothing twice.** The host writes down a `message_id` before it passes the message to the program. The same
  `message_id` again is not sent again and gets the same answer. The same holds for an answer to a permission.
- `n` is the counter of the host: it starts at 1 in every `run_dir`, grows by one and is stored with the event before
  anybody sees it. It is not the `seq` of the journal. The core stores the last `n` of a run in the same transaction as
  the journal entries made from it, and after a restart goes on with `events(after=n)`. So nothing is lost or doubled.
- **Permissions.** An adapter passes on the facts: `action`, `command`, `cwd`, `paths`. It never decides and does not fill
  in `risk`. The core does that, with `nexus2.host.paths`, which compares final paths, and then applies the rules.
- **The end of things.** Every turn that has begun ends with exactly one `turn.finished`. `events` ends with the program.
  `send` raises `SessionGone` if the program has ended and has certainly not taken the message: the core then opens a new
  session with `resume`. Every other error means that nobody knows. `reattach` also returns a session for a program that is
  dead while its `run_dir` has events nobody has read, and `None` if there is nothing to read.
- Queued messages belong to the core. It sends the next one when a turn has finished.
- **A message in the middle of the work.** `Probe.steer` says what the program can do: `native` (takes it at the next
  step), `after_turn` (only when it has finished) or `none`. `send(mode="now")` never falls back in silence. Without
  `native` it raises `CannotSteer`, the message stays with the user, and the window offers two buttons: put it in the
  queue, or stop and go on with it. Claude Code and Codex are both `native`, see [probe-results.md](probe-results.md).

`app/fake/` has programs that behave like `claude` and `codex` from a script: answer, take a message in between, ask for
permission, hang, crash, hit the limit, leave a child process behind. The other parts use them for their tests.

## Repairs

What is missing (Git, Claude Code, Codex, WebView2) is installed by the window in C#, not by the service, so that it works
without one. The page asks for it over the bridge by a code from a fixed list, never with a command. Every installation
needs a click, shows what comes from where, and is followed by `POST /api/agents/check`. Signing in happens in the official
program.

## Layout and order

The core brings `app/service/pyproject.toml` (package `nexus2`) and a `FakeSession`, so that it does not wait for the
adapters. The window starts with a small mock of this API of its own, and is built with Vite, React and TypeScript into
`app/web/dist`. `app/desktop` stays with .NET Framework 4.8 and its own compiler. `app/installer` packs the service with
PyInstaller as a folder and everything with Inno Setup, for the current user, without administrator rights. The branches
meet in `agent/nexus-2` after the first round, merged by the core: first agents, then window.
