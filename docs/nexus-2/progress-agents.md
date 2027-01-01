# NEXUS 2 agents progress

## 2027-01-01 | Preparation

- Created a separate Windows clone outside OneDrive. Verified that agent/n2-agents and origin/claude/happy-shannon-p2ll67 both point to 6254ff1.
- Read rules.md, contract.md v1, requirements.md v3 and AGENTS.md. No implementation or CLI runs yet.
- Scope covers A1, A7, С3, Л1, Л2, Б1, Б5, W2, active-turn input for Р2 and probe for W5.
- Next, wait for the user before starting the scripted probes. Estimate the live run separately and wait for explicit consent before spending quota.

### Needed from others

- Core, subject to user agreement: identify the model group independently of the window name in limits.changed and Window. Specify the scale of used.
- Core: define a stable per-run replay cursor for events(after), separate from the global journal sequence. Clarify how transient deltas are handled on replay.
- User: confirm the behavior of immediate input if a CLI cannot steer. Do not silently queue or interrupt.
- Б1: a path check alone cannot bound arbitrary shell effects. Treat ambiguous actions as requiring a decision before execution.

### Verification

| Requirement | Check | Result | Date |
| --- | --- | --- | --- |
| Preparation | Compare branch and base commit IDs in a separate Windows clone | Match | 2027-01-01 |

## 2027-01-01 | Step 1, offline checkpoint

Merged c296adb and fe2df3f from the contract branch. Read v2 and v3. The four initial questions are resolved.
The host will persist message and permission IDs before forwarding, assign local event numbers, and contain
the CLI in a non-breakaway job named with the Local\NEXUS2-agent- prefix. The adapter forwards facts.
The core assigns risk. No speculative fallback for immediate input.

Added scripted stream-json and app-server processes, an offline Windows probe and tests. The baseline
Claude fixture defers the update. The Codex fixture uses it during the turn. These are deliberately
different hypotheses. Neither result establishes what the installed programs actually do.

| Requirement | Check | Result | Date |
| --- | --- | --- | --- |
| Р2 | Match a random correction against turn boundaries for both fixtures in all three modes | Passed | 2027-01-01 |
| Б3 support | Deny the matching request, ignore unrelated reply, send follow-up | Both fixtures continued | 2027-01-01 |
| А7 | Restart process with session id and recall a random marker across distinct sessions | Passed on fixtures | 2027-01-01 |
| Л1 | Normalize shares, percentages, resets and missing data | Separate 24% and 87% five-hour groups, unknown stays null | 2027-01-01 |
| Л2 | Inject dummy keys into the parent environment and verify the child allow-list | Passed for offline launcher only | 2027-01-01 |
| Б5 | Interrupt, observe CLI and child, kill parent, wait on child handle after release | Child survived parent in both cases, none left after cleanup. Job test pending | 2027-01-01 |
| W2 | Windows subprocesses in temporary Cyrillic paths with spaces and UTF-8 text | Passed. Exact CI path pending | 2027-01-01 |
| А1, W5 | Check actual installation and subscription | Pending live approval | 2027-01-01 |
| С3, Б1 | Host recovery and final path checks | Pending steps 2 and 4 | 2027-01-01 |

Ran Python 3.12.3 with -B -W error -m unittest discover -s app/service/tests/agents -v and -B app/fake/probe.py.
All eight tests passed in the separate clone. Checked hang, crash, tool plan and exit code, and simulated
quota refusal. An earlier run misclassified deferred Codex input when turn completion preceded an RPC reply.
The probe now consumes previously buffered notifications in order. The failing case remains in the suite.

### Next and needed from others

No contract changes requested at this checkpoint. Wait for explicit approval before running either official
CLI. Proposed budget per agent is three short turns plus one correction, no retries. Allow for an extra
turn if the correction is deferred. See app/fake/README.md for the procedure. Record sanitized live results,
recommend steering behavior and push only agent/n2-agents after the probe. Wait before step 2.

## 2027-01-01 | Step 1, script for independent review

Pushed the accepted offline checkpoint 6363d0c unchanged before updating the plan.
The user requires an independent script review and then explicit approval. Neither official CLI was run.
Review live_probe.py and probe_guard.py under app/service/tests/agents. See app/fake/README.md for the procedure.
The supervisor here protects one experiment only. The persistent service host is still pending.

| Check | Offline result | Live evidence |
| --- | --- | --- |
| Closed HTTP, HTTPS and all-protocol proxy | Both fixtures saw the reserved loopback address. Connection refused | Not applicable |
| Four messages including steering and restart, 300 seconds per agent | Fifth message rejected. Clock boundary tested. Short watchdog killed a hanging worker and child | Pending |
| Subscription and model selection | Simulated login, low effort and overage checks passed. Billing variables excluded | Pending |
| Sandbox | Explicit MXC only. Stop for user review on failure, no installation or system changes | Pending |
| Timing | Separate send, acknowledgement, command end, answer and turn boundary. Missing acknowledgement remains unknown | Pending |
| Refusal and resume | Only the exact timer is eligible for approval. Unexpected file creation detected in a temporary test | Pending |
| Stop | Job membership verified before worker release. No survivors in the watchdog test | Pending |
| Reporting | Sanitized numeric usage and separate model-group windows. Interrupted usage may be incomplete | Pending |

All 19 offline tests passed on Python 3.12.3 with warnings treated as errors. Repeated the standalone fixture probe.
An early watchdog test counted an extra console host. Detached the supervisor worker from the console and verified
the original process count assertion. No real accounts or quota used for these tests.

Next: wait for review and explicit approval. Stop on the first unexpected outcome, do not retry. Record actual
models, usage, timing and process counts only after the live experiment, in a sanitized table.
