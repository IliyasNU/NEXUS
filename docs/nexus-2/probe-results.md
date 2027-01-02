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
