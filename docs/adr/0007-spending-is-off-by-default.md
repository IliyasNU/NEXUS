# 0007. Paid usage is off by default and enforced in three places

Status: accepted

## Context

A stray `ANTHROPIC_API_KEY` in the shell silently moves `claude -p` from the subscription to
metered API billing. The other CLIs behave similarly. Asking agents to be careful is no control.

## Decision

1. **Before launch**: the child environment is built from an allow-list. API-key variables are
   never passed for a subscription pool. A pool with `billing = "api"` is not schedulable until
   a human authorises an amount.
2. **During the run**: if the stream reports API-key auth or paid overage on a subscription
   pool, the run is stopped.
3. **After the run**: reported cost is booked against the authorised amount. Once it is used up
   the pool is no longer schedulable.

A pool of this kind runs one agent at a time, so the remaining amount is always known, and the CLI
gets it as its own limit. That needs an adapter whose CLI reports costs and honours a limit, which
today is only Claude Code. NEXUS refuses to put any other agent on a paid pool.
