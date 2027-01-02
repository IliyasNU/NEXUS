# What Claude Code and Codex really do

Checked on 2 January 2027 with the unmodified programs, Claude Code 2.1.358 and Codex 0.180.0, on Linux. A local server
stood in for the model ([fake_models.py](../../tests/fake_models.py)) and every way to the network was closed, so no
subscription was used. What is shown is what the programs do with a message. Whether a model heeds it is not shown.
**On Windows all of it has to be repeated in the same way**, which costs nothing either.

| Question | Claude Code | Codex |
|---|---|---|
| A message while a command runs | In the next request to the model, right after the command, in the same turn. `steer: native` | The same with `turn/steer`. `steer: native` |
| When the program confirms it | With `--replay-user-messages`, when it takes the message, so after the command | At once, as the answer to `turn/steer` |
| Request for permission | `control_request` with `can_use_tool`, **only with `--permission-prompt-tool stdio`** | `item/*/requestApproval`, not tried here |
| Without that option | No request at all. The tool is refused and a `system` event `permission_denied` says so, also with `--permission-prompts host` | |
| After "no" | The file is not there, the conversation goes on | not tried here |
| Stop | `control_request` with `interrupt`: 0.05 s. The turn ends as `result` with `subtype: error_during_execution` and `is_error: true`. That is `stopped`, not `failed` | `turn/interrupt`: 0.03 s, status `interrupted` |
| Processes after the stop | None left | One of its sandbox was still there after a second. The job has to end it |
| The same process after a stop | Takes the next message | not tried here |
| `--resume` in a new process | Brings the whole history back | see `thread/resume` |

Harmless commands such as `sleep 5; echo done` ran in Claude Code without a request. It has a list of its own of what only
reads, and the core sees such commands as `tool.started` only.

Command line of Claude Code used here:

```
claude -p --input-format stream-json --output-format stream-json --verbose --replay-user-messages
  --include-partial-messages --permission-prompts host --permission-prompt-tool stdio --permission-mode manual
  --safe-mode --tools Bash,Write --session-id ID        # or --resume ID
```

Answer to a request: `{"type": "control_response", "response": {"request_id": ID, "subtype": "success", "response":
{"behavior": "allow", "updatedInput": INPUT}}}` or `{"behavior": "deny", "message": "…"}`.

The address of the local server goes to Claude Code as `ANTHROPIC_BASE_URL` with an invented `CLAUDE_CODE_OAUTH_TOKEN`, to
Codex as a model provider of its own, as in [test_contracts.py](../../tests/test_contracts.py). `HTTPS_PROXY`, `HTTP_PROXY`
and `ALL_PROXY` point to a closed port, so that a mistake cannot reach a real service.

## The same on Windows

Checked on 2 January 2027 on Windows 11 with the installed Claude Code 2.1.357 and Codex 0.159.3, in the same way: local
server, invented sign-in, closed network. The checks stay in the repository:
[test_real_programs.py](../../app/service/tests/agents/test_real_programs.py) and
[test_service.py](../../app/service/tests/agents/test_service.py).

| Question | Claude Code | Codex |
|---|---|---|
| A message while a command runs | In the next request, same turn | The same |
| Request for permission | For every tool, if a `PreToolUse` hook registered over `initialize` answers `ask`. Without the hook Claude Code runs what it or the settings of the user allow, and the core does not see it | With `approvalPolicy: untrusted` for everything except a short list of its own. What is accepted still runs in the sandbox |
| After "no" | Nothing happened, the conversation goes on | The same |
| Stop | Ends within 5 seconds with everything it has started, and the next message works | The same |
| A new process with the old session | Knows the conversation | The same |
| The service dies meanwhile | The work goes on, a request waits for the new service | The same |

What is different on Windows:

- **Codex gives its sandbox access to the whole `%TEMP%`** before the first command. In the folder of a user that takes minutes
  and looks like a command that hangs. Every run gets a small temporary folder of its own.
- **A proxy in the environment makes Codex ask for administrator rights**, because the firewall rules of its `elevated` sandbox
  name the port. So this sandbox was not tested with a closed network. The tests use the `unelevated` one, which may not write
  in some folders.
- **`thread/start` writes the folder into the user's `config.toml` as trusted.** With `-c projects={...}` on the command line
  it does not.
