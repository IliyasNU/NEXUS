# 0004. A private git hub, disposable workspaces, NEXUS-owned history

Status: accepted

## Context

Linked `git worktree`s share one `.git`: an agent can rewrite refs, config and hooks of the
real repository. An agent can also leave stray processes that keep writing after a handoff.

## Decision

- Each project has a private bare repository (the *hub*) inside `NEXUS_HOME`. The user's
  repository is only read, until the user accepts a result. Then NEXUS adds one new branch to
  it, and never touches the checkout or an existing branch.
- Every run gets a **new** workspace created from a checkpoint. Agent B never works in agent
  A's directory, so a stray process of A cannot corrupt B's work.
- Checkpoints snapshot the working tree straight into the hub with the hub's own config and a
  private index. The workspace's `.git` is never read: an agent may commit, reset or plant
  hooks and filters there without any effect on NEXUS.
- A repository that an agent creates inside its workspace becomes a plain directory in the last
  snapshot. Project generators run `git init`, and git would record only a pointer to such a
  directory: its files would be lost. Submodules of the project are left alone.
- Integration uses `git merge-tree` and a compare-and-swap ref update. No checkout is needed.
  A conflict is materialised with markers in the next run's workspace. Git writes none where one
  side deleted the file or where it is binary, so the brief says how to see both versions, and an
  independent reviewer looks at the choice.
- Integrated work is one commit per task, authored with the repository's configured identity.
  Which agents worked on it is recorded in NEXUS, not in commit messages.

## Consequences

- Files ignored by git (`node_modules`, `.venv`) are not carried over. Projects declare
  `setup` commands instead.
- Agent commit history is not preserved, only content. Checkpoints provide the history.
- A workspace is a full copy. With 60,000 files and 440 MB of history it takes 8 to 13 seconds to make on
  four processors, and the check of a result as long again. Both happen beside the loop, so other agents do
  not notice. The hub packs the objects of old checkpoints by itself.
- A file kept in Git LFS is its pointer in a workspace, because hub and workspace run no filters.
  A `setup` command can fetch the content if a task needs it.
