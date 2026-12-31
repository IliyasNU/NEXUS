# 0010. Conversations stand beside objectives, and the whole text goes along

Status: accepted

## Context

An objective is the right form for work, but not for a question. The user wants to talk with the agents about a
project in the dashboard as well, and everything that exists has to stay as it is.

## Decision

- **A section of its own.** Conversations have their own tables (`chats`, `chat_messages`), commands
  ([chats.py](../../src/nexus/chats.py)) and life cycle ([engine/chat.py](../../src/nexus/engine/chat.py)).
  Objectives, tasks and runs know nothing about them.
- **An answer is a process** of the agent's CLI with a supervisor, like a run ([ADR 0003](0003-detached-run-supervisor.md)).
  It works in a copy of the last commit that is deleted afterwards. The tools for editing are off where the CLI has
  such a switch, and what it writes all the same is lost.
- **The conversation goes along as text, each time.** The sessions of the CLIs would save tokens, but only the program
  that wrote one can continue it. With the text any agent can go on, so when a limit is reached another one answers the
  same question. [ADR 0001](0001-context-is-rebuilt-not-transferred.md) rules out transcripts for work, where files and
  checks say more and more reliably what has been done. In a conversation the text is the thing itself.
- **An agent proposes, the user starts.** An answer may end with a proposal. It becomes an objective when the user
  clicks. The click replaces the approval of the plan, because the same card shows its tasks and checks. The agent can
  set neither who does the work nor that nobody reviews it. The result is accepted as always.
- **Never on paid agents.** An amount is authorised for work, and questions are typed quickly.

## Consequences

- Long conversations cost more with every message. An agent gets the last 60,000 characters.
- With another agent, another provider sees the conversation.
- Answers do not count towards the number of parallel runs: somebody is waiting in front of the screen.
- Text appears message by message, not letter by letter.
- A running task cannot be steered from a conversation yet.

## What would change this

If conversations grow long in practice, a session of the CLI could be continued as long as the agent stays the same.
