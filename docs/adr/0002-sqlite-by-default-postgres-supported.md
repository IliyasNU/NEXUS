# 0002. SQLite by default, PostgreSQL supported, one writer at a time

Status: accepted

## Context

The stated preference is PostgreSQL. NEXUS is a single-user local tool on a 16 GB laptop,
and it has to come back after a crash or a WSL restart without anything else being up first.

## Decision

- SQLite (WAL, `synchronous=FULL`) is the default. State is one directory: no server to start,
  and a backup is a copy.
- PostgreSQL is a supported alternative, selected with `NEXUS_DATABASE_URL`. The same test
  suite runs against both.
- SQL goes through SQLAlchemy Core with a portable schema. No ORM.
- Write transactions are serialised on both backends (`BEGIN IMMEDIATE` / an advisory lock).
  Every state change is a short read-check-write transaction, so guards are plain Python and
  event ids are strictly ordered.

## Consequences

- Throughput is bounded by one writer. That is far above what a handful of agents produce.
- PostgreSQL adds nothing for one user today. It becomes the better choice when several
  machines or users share one instance; that is the trigger to change the default.
