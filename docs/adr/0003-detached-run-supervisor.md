# 0003. Every process runs under a detached supervisor with its own run directory

Status: accepted

## Context

If the agent process is a child of the orchestrator, restarting the orchestrator kills the
agent or breaks its pipes. Work and quota are lost, and after a crash it is unclear whether
an agent is still running, which is how duplicate execution happens.

## Decision

Agent, verification, review and planning processes all start through a small stdlib-only
supervisor (`nexus.runner.shim`), detached from the daemon, in the style of containerd shims.
The run directory is the contract between them:

| File | Meaning |
|---|---|
| `spec.json` | what to run; written before launch |
| `claim` | created with `O_EXCL`; whoever creates it owns the only launch |
| `alive.lock` | `flock` held for the supervisor's lifetime; the kernel frees it on any death |
| `stdout.log`, `stderr.log` | raw output, tailed by byte offset |
| `cancel.json` | request to stop |
| `exit.json` | written atomically, last, after every descendant is dead |

After a restart the daemon re-adopts live runs and finalises finished ones. A run that was
recorded but never claimed is launched again in the same directory, and the claim makes that
safe. A dead supervisor without `exit.json` means the run was interrupted.

Descendants are found through a marker variable in their environment, so processes that
escaped the process group are killed too.

## Consequences

- Restarting or upgrading the daemon does not interrupt agents.
- Requires Linux (`flock`, `/proc`, `prctl`). On Windows, NEXUS runs inside WSL2.
