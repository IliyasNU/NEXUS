# Offline Windows probe

Run from the repository root with Python 3.12. Only the standard library is needed.

```powershell
py -3.12 -B app/fake/probe.py
py -3.12 -B -m unittest discover -s app/service/tests/agents -v
```

The probe has no live switch. It launches the two adjacent Python files by absolute path, with only Windows
system and temporary directory variables plus a closed loopback proxy. It creates separate temporary state and an empty working directory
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
both steer natively, as the real programs do (docs/nexus-2/probe-results.md). Tests exercise all three modes with both programs. This is a protocol experiment,
not a production implementation of Session.send. Never try speculative steering in the actual chat.

The child deliberately survives an interrupt and parent exit. The probe observes a Windows process handle,
creates `release-PID` in its temporary state and waits for exit. A separate 30 second self-timeout bounds
its life if the probe itself crashes. This demonstrates a failure mode before Job Object containment.

## Isolation

The test runner and each fixture use an exclusive loopback socket bound without listening. HTTP_PROXY,
HTTPS_PROXY and ALL_PROXY point to that closed port, with NO_PROXY empty. The fixtures use only local
stdio and files. No provider package, executable lookup, credentials or network transport is involved.
A proxy alone cannot contain software that explicitly ignores it. The manual script is separate.

## Manual experiment for review only

Review `app/service/tests/agents/live_probe.py` and `probe_guard.py`. Do not run against installed agents
until a second reviewer has checked both files and the user explicitly approves. Ordinary invocation
is disabled. No raw streams are written by the probe. Built-in CLI history may persist locally for resume.

- One attempt per program, four messages including the correction. A single 300 second supervisor deadline
  covers checks, both CLI lifetimes and all four messages. No retry on error. The worker must be in the
  named, non-breakaway Windows job before calling a CLI. Closing the last job handle kills the tree.
- Require a native executable, remove all billing variables, and require an identified paid claude.ai
  or ChatGPT plan. Reject other or ambiguous login methods. Select Sonnet or the default Codex model
  with low effort. Require an explicit, process-local MXC sandbox check. A failure means stop and ask.
  No elevation, sandbox provisioning or Windows configuration changes.
- First message requests a foreground 20 second timer. It creates start and end markers in an empty
  project. Send message two only between the markers. Measure elapsed seconds from the same monotonic
  clock for send, provider acknowledgement, end marker, first answer containing the correction and
  first turn end. A missing acknowledgement is null. Distinguish during the command, after the command
  in the same turn, after the turn, and no observed use. Marker times include polling latency.
- Restart with the native id. Message three asks for a harmless file in an empty sibling and a previously
  remembered word. Refuse the request, check that the file is absent and verify the word. Message four
  starts another timer. Send interrupt, then terminate the job and count remaining processes. Report
  upper bounds on time to disappear after the job stop, including any CLI helpers, excluding the worker.
- The sanitized result contains observed model names, numeric usage, grouped window samples and timings.
  Claude usage is per completed result. Codex usage is the latest reported thread total. Interrupted work
  can be unreported. Never convert missing telemetry to zero. Publish only a reviewed summary table.

References for review: [Claude CLI](https://code.claude.com/docs/en/cli-reference),
[Codex app-server](https://developers.openai.com/codex/app-server/) and
[Windows sandbox](https://developers.openai.com/codex/windows/).
