# Roadmap

A milestone is done when its exit criterion has been demonstrated by a test or a recorded run,
not when the code exists. Current status and evidence: [PROJECT_STATE.md](PROJECT_STATE.md).

| # | Milestone | Exit criterion |
|---|---|---|
| M0 | Research and design | Every provider claim has an evidence level; decisions recorded as ADRs |
| M1 | Durable core and cross-agent continuity | Agent A stops on a quota error after 2 of 5 criteria; agent B, given only the packet, finishes; an independent check passes 5/5. Killing the daemon at every state-changing step loses no checkpoint and starts no run twice |
| M2 | Real CLI agents | The same scenario passes with a real agent continuing work started under another provider's CLI. Adapters pass contract tests against the real binaries |
| M3 | Task graphs in parallel | Independent tasks overlap in time; a merge conflict is resolved by an agent; the merged result is re-verified before it lands |
| M4 | Control and trust | Reviewer is never an author; no agent-facing surface can approve; unapproved API spending cannot start |
| M5 | API and MCP | Everything the dashboard does goes through the API; an MCP client can claim, work on and submit a task |
| M6 | Dashboard | Objective, graph, live run, diff, resources, context, approvals, in Russian; checked in a browser |
| M7 | Hardening | Agents run without access to NEXUS state (bubblewrap); independent review findings are closed |
| M8 | A product, not a repository | One command installs it, a second one opens it. Nothing has to stay open, everything that was added can be changed and removed, and it survives large repositories, hours of trouble and a full disk |

## Next

Ordered by value. None of this is built.

1. **What only daily use can show**: a real limit, larger work, Antigravity. Steps: [HANDOFF.md](HANDOFF.md).
2. **Steering from a conversation**: a message for the agent that is working on a task.
3. **Verification in containers**, for projects whose checks need services.
4. **Remote collaborators**: an authenticated, tunnelled MCP endpoint, if dots or Duet turn out
   to support it. It widens the attack surface, so it needs its own decision record.
5. **Selection from history**: more signal than the success rate, once there is enough data.
