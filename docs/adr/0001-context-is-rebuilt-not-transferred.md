# 0001. Context is rebuilt from evidence, not transferred from a conversation

Status: accepted

## Context

The core requirement is that agent B can continue agent A's work without A's conversation.
The obvious design is to ask A for a summary when it stops. That fails exactly when it is
needed: an agent that hit its usage limit, crashed or was killed cannot write anything.
Session formats are also provider-specific, so `resume` never crosses a provider boundary.

## Decision

NEXUS owns the state and treats agents as replaceable workers. A handoff packet
(`nexus.handoff/1`) is built by NEXUS from what it holds itself, at the moment it is needed:

1. **Facts** NEXUS established: the checkpoint tree, the diff, and the result of running the
   acceptance checks on that exact tree. Remaining work is *computed* from failing criteria.
2. **Claims** recorded *while* the agent worked: a progress file (`.nexus/PROGRESS.md`) the
   agent keeps up to date, and a digest of its normalized event stream.
3. **Project memory**: decisions and constraints, with their author.

Facts and claims are labelled differently in the packet, and a claim never overrides a fact.
Text written by an agent is passed on as data, not as instructions.

Provider-native resume is not used. If it is added it will be an optimisation for the
same-agent case, never something correctness depends on.

## Consequences

- Continuity works for any agent that can read files and edit a working tree.
- An agent that ignores the progress file still hands off; only the claims section is thinner.
- Reasoning that never reached a file, a decision or a check is lost. This is the accepted cost.
- Quality depends on acceptance checks. A task without checks can be handed off, but its
  "remaining work" is only a claim, and the packet says so.
