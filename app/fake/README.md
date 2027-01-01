# Offline Windows probe

Run from the repository root with Python 3.12. Only the standard library is needed.

```powershell
py -3.12 -B app/fake/probe.py
py -3.12 -B -m unittest discover -s app/service/tests/agents -v
```

The probe has no live switch. It launches the two adjacent Python files by absolute path, with only Windows
system and temporary directory variables. It creates separate temporary state and an empty working directory
named `Мои проекты\тест 1`. The fixture never executes the command described in a permission request.

## Using the fixtures in other tests

Supply a JSON script and an isolated, writable state directory outside the test project. For example, write
`{"steer":"native","steps":["remember","permission","echo","limit"]}` to a temporary file. Launch with
an argument list and UTF-8 JSON lines on stdin/stdout. Use absolute paths.

- Python, `claude.py --script FILE --state DIR`, optionally `--session-id UUID` or `--resume UUID`.
  Send a stream-json user message with string content. Answer a `can_use_tool` request using its
  `request_id` in a control response. An interrupt is a control request.
- Python, `codex.py app-server --script FILE --state DIR`. Initialize, start or resume a thread, then send
  `turn/start`, `turn/steer` or `turn/interrupt`. Answer the server request with its original id and a
  decision of `accept` or `decline`. See the probe client for the exact subset.

One step is consumed per turn. The script restarts on process launch. Only the remembered value persists,
keyed by native session UUID. Missing steps echo the input. Optional `limits` contains a simulated
Claude rate limit info object or Codex rate limits result. See `SAMPLES` in the probe.

| Step | Effect |
| --- | --- |
| echo, remember, recall | Echo input, save one string, or retrieve it |
| permission | Wait for the matching answer, then report the decision and effective input |
| tool | Emit synthetic tool events, including a plan and exit code for Codex |
| limit, crash | Report simulated quota exhaustion or exit with code 17 |
| hang | Ignore stdin, with a 30 second safety timeout |
| child | Start a real, inert child and report its PID in a fixture-only event |

The probe sends a random correction while an approval is pending. Only the **answer** identifies
`native`, `after_turn` or `none`. A replayed input or RPC receipt alone proves nothing. The baseline scripts
intentionally differ. Tests exercise all three modes with both programs. This is a protocol experiment,
not a production implementation of Session.send. Never try speculative steering in the actual chat.

The child deliberately survives an interrupt and parent exit. The probe observes a Windows process handle,
creates `release-PID` in its temporary state and waits for exit. A separate 30 second self-timeout bounds
its life if the probe itself crashes. This demonstrates a failure mode before Job Object containment.

## Proposed single live experiment (manual approval required)

1. Check official executable paths, versions, help, Codex schema, subscription status and Windows sandbox
   before any prompt. Exclude billing variables. Stop on uncertainty, API billing or paid overage.
2. Use a fresh empty temporary directory per program. Ask it to remember a random word, request one
   harmless, local tool action and return a short marker after refusal. Send a second random marker
   while it is busy. Deny the action. Compare the first and subsequent final responses. An absent
   approval, missing acknowledgement or ambiguous boundary is inconclusive.
3. Restart using the native id alone and ask for the remembered word without repeating it.
4. Interrupt one short turn once work starts. Observe the process tree before and after closing the CLI.
   Check only provider-reported windows. Never exhaust a subscription to test limits.
5. No retries or real calls in CI. Keep only sanitized observations and version numbers. Do not commit
   raw streams, credentials, local paths, or native session identifiers.
