# Provider capability matrix

Checked on 2026-12-23. [Subscription runs on 2026-12-25](evidence/2026-12-25-wsl.md). Every claim carries the kind of evidence behind it:

- **[V]** verified here by running the binary, including real subscription runs for Claude Code and Codex
- **[C]** contract-tested: the real binary, but a scripted model server on the same machine. What the
  program accepts, prints and does is real. What the provider's servers answer is imitated
- **[D]** stated by the vendor's own documentation, package or repository, which was read
- **[S]** seen only in search results; the page itself could not be opened from the build machine
- **[?]** unknown: nothing found, or sources conflict

## Summary

| | Claude Code | OpenAI Codex | Antigravity CLI | Gemini CLI | ChatGPT dots | Claude Duet |
|---|---|---|---|---|---|---|
| Role in NEXUS | worker | worker | worker | legacy worker | collaborator | collaborator |
| Programmatic execution | yes, `claude -p` [V] | yes, `codex exec` [V] | yes, `agy -p` [D] | yes, `gemini -p` [D] | no API found [S] | no API documented [D] |
| Event stream | `stream-json` [V] | `--json` JSONL [V] | `stream-json` [D] | `stream-json` [D] | no | no |
| Structured final output | `--json-schema` [V] | `--output-schema` [C] | `--json-schema` [D] | no [?] | no | no |
| Sessions | `--resume`, `--session-id` [V] | `exec resume`, `fork` [V] | `--conversation` [D] | yes [?] | in the app | in the app |
| Cancellation | signal; SIGTERM exits 143 [D] | signal [?] | Ctrl+C, reported as `interrupted` [D] | signal [?] | in the app | in the app |
| Token usage | in `result` [V] | in `turn.completed` [V] | in `result.usage` [D] | in `result` [D] | no | no |
| Reports that the limit is reached | `rate_limit_event` with `rejected`, then `result` with `is_error` [C] | `turn.failed`, a text with the reset time [C] | exit code 3 and an `AGY_ERROR` line for any error [D], its wording at the limit [?] | [?] | in the app | in the app |
| Remaining quota | `rate_limit_event`: 5 h and 7 d utilisation, reset time [V] | app-server `account/rateLimits/read` [V] | `agy usage`, no model call [D] | [?] | in the app | in the app |
| Uses the subscription | yes [V] | yes, ChatGPT sign-in [V] | yes, Google AI plans [D] | **no, ended 2026-06-18** [D] | yes [S] | yes, shared plan limits [D] |
| Can use a NEXUS MCP server | yes, local stdio [C] | yes, local stdio [D] | yes [D] | yes [D] | public HTTPS server only [S] | not documented for Duet [D] |

## What this means for NEXUS

**Gemini CLI is no longer usable with a personal Google plan.** Its README states that free, Pro
and Ultra access moved to Antigravity CLI on June 18, 2026. It remains for Code Assist
Standard/Enterprise and paid API keys. Use the Antigravity adapter. The Gemini adapter is kept
for those accounts and is off by default.

**Dots and Duet cannot be scheduled.** They are always-on assistants without a documented way to
start, stop or read work from outside. NEXUS works with them through a handoff bundle that you
paste or attach, and checks what comes back exactly like agent work.

**Claude Code: an API key silently wins.** In `-p` mode `ANTHROPIC_API_KEY` is "always used when
present" [D], which moves the run to metered billing. NEXUS never passes it to a subscription run.

## Claude Code

Versions 2.1.357 and 2.1.358, signed in with a subscription.

- `claude -p` draws from the plan limits. A move to a separate credit was announced and then
  paused on June 15, 2026 [D]. If that changes, the pool settings here need a review.
- `rate_limit_event` was captured from a real run [V]. Besides the documented fields it carried
  `unifiedWindows.five_hour` and `.seven_day` with `utilization` and `resetsAt` (Unix seconds).
  `unifiedWindows` is not in the SDK types, so the parser treats it as optional.
- A run that dies on a rate limit still has `subtype: "success"`. `is_error` is the field to
  check [D].
- `system/init.apiKeySource` is `"none"` on subscription auth [V]. NEXUS uses it to detect API billing.
- Runs in `-p` mode execute project hooks "even in a folder you've never trusted" [D]. NEXUS
  passes `--safe-mode`, so a hook planted by a previous agent does not run.
- Terms: subscription sign-in is for ordinary use of Claude Code, and products must not route
  requests through users' plan credentials [D]. NEXUS starts your own unmodified, signed-in
  binary on your machine and never handles the credentials. The documentation does not address
  personal local automation in so many words. If you offered NEXUS to others, this would need
  another look.

Sources: [headless](https://code.claude.com/docs/en/headless.md),
[authentication](https://code.claude.com/docs/en/authentication.md),
[legal](https://code.claude.com/docs/en/legal-and-compliance.md),
[plan usage](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan),
[installation](https://code.claude.com/docs/en/setup), types from `@anthropic-ai/claude-agent-sdk`.

## OpenAI Codex

Version 0.180.0 with a ChatGPT subscription. Both directions of the Todo handoff were
verified with simulated cutoffs. The real refusal at the limit remains unverified.

- `codex exec --json` prints `thread.started`, `turn.started|completed|failed`,
  `item.started|updated|completed` and `error` [C]. The list is from the official
  `@openai/codex-sdk` package [D].
- At the limit the stream carries only a text. The program writes it itself from the server's refusal,
  and it ends in "try again at" and a local time [C]. NEXUS reads the time from there. The structured
  `usageLimitExceeded` code exists only in the app-server protocol [D].
- `account/rateLimits/read` returns `usedPercent`, `windowDurationMins` and `resetsAt` for the
  primary and secondary window [V]. Reset times arrive as Unix seconds and are stored as UTC timestamps.
- Plus has a five-hour and a weekly window; Pro has a weekly window only [S].
- `CODEX_API_KEY` switches to API billing. NEXUS strips it, and before every run it checks that
  `codex login status` says "Logged in using ChatGPT". Codex could enforce this itself with
  `forced_login_method`, but on a mismatch that setting signs the user out, so NEXUS never uses it.
- Codex puts every command into a bubblewrap sandbox of its own. Inside the one of NEXUS that works only
  where nested user namespaces are allowed. `scripts/setup.sh` tests this [C].
- It can be installed without Node.js, with the script that the
  [README of the program](https://github.com/openai/codex) names [D].

## Google Antigravity CLI (`agy`)

Not installed on the build machine: `antigravity.google` was not reachable. **The adapter is
experimental until it has run against the real binary.**

- Headless mode, output formats, exit code 3 with an `AGY_ERROR: {...}` line on stderr, and
  `agy usage` are taken from the official changelog [D].
- Exact field names of the stream come from search excerpts of the docs [S].
- A denied tool call does not fail the run: it continues and exits 0 [S]. A clean exit is
  therefore no proof of completed work, which is one more reason to verify independently.
- "AI credits" are paid overage controlled by a user setting. NEXUS cannot see that setting, so
  keep it off.
- The sign-in is kept in the system keyring [D]. On Linux that is a service on the D-Bus of the user,
  which the sandbox hides, because the same bus can start programs outside of it. Whether `agy` finds
  its sign-in then is unknown [?]. If it does not, `"writable": ["/run/user/1000/bus"]` in the `config`
  of the agent opens the bus for this agent, and with it a way out of the sandbox.

Sources: [repository and changelog](https://github.com/google-antigravity/antigravity-cli),
[README](https://github.com/google-antigravity/antigravity-cli/blob/main/README.md),
[headless mode](https://antigravity.google/docs/cli/headless/).

## ChatGPT dots

Always-on agents inside ChatGPT, each with a cloud computer [S]. No public API, CLI or webhook was
found. OpenAI's help pages were not reachable from the build machine, so this deserves a second
look from yours. ChatGPT can add a custom MCP server, but only a remote one [S], so a NEXUS on
`localhost` is out of its reach without a tunnel, and NEXUS does not set one up.

## Claude Duet

Proactive agent on Pro, Max, Ultra and Team plans, sharing the plan's limits. Not offered in the
EEA, the UK and Switzerland. It can message Claude Code sessions, but no API, CLI, webhook or
custom MCP support is documented for Duet itself [D].

Because Duet, Claude and Claude Code share limits, background work by Duet reduces what is left
for NEXUS. The next `rate_limit_event` shows it.

Source: [help article](https://support.claude.com/en/articles/17631495-get-started-with-claude-duet).
