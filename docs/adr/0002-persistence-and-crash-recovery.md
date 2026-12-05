# ADR-0002: An append-only SQLite event log, resume by replay

- **Status:** Accepted
- **Date:** 2026-11-18
- **Deciders:** Bakari Holmes

## Context

v1 keeps every session in an in-memory dict. A restart loses in-flight and finished runs. An agent run is worse than a workflow run here: it makes paid model calls and can take side effects (saving a memo), so "start over" costs money and can repeat an action.

The failure to design for is the process dying at any instruction: between a model response and writing it down, between starting a tool and finishing it, between finishing a tool and writing its result.

## Decision

**Event sourcing on SQLite** (`backend/app/agent/store.py`). Each run is an ordered, append-only list of events. Nothing is updated in place except the run's status row.

| Event | Written when |
|---|---|
| `run_started` | The goal is accepted |
| `llm_response` | A model response arrives (full content blocks, stop reason, usage) |
| `tool_started` | Just before a tool runs |
| `tool_completed` | Just after it returns (result, `is_error`) |
| `context_compacted` | The history is replaced by a summary ([ADR-0004](0004-context-management.md)) |
| `run_completed` / `run_failed` / `run_stopped` | The run ends |

1. **Each append is its own committed transaction.** WAL mode. After `append` returns, the event survives a `kill -9`.
2. **Resume is replay.** `AgentRunner.resume(run_id)` rebuilds the exact `messages` list from the events and continues from the first step that has no recorded outcome. A recorded model response is never requested again.
3. **Idempotency keys.** Every event can carry a unique key (`{run_id}:llm:{step}`, `{run_id}:tool:{tool_use_id}:started`, ...). A duplicate append returns the existing event instead of writing a second one.
4. **At-least-once execution, exactly-once effects.** A tool with a `tool_started` but no `tool_completed` ran or partly ran before the crash. On resume it runs again (at-least-once), so every tool handler receives `ctx.idempotency_key = "{run_id}:{tool_use_id}"`, and side-effecting handlers must use it to make the second run a no-op. `save_recommendation` writes to a file named by a hash of that key.
5. **Retries with backoff** for model calls (`retry.py`): exponential backoff with jitter on 429, 5xx, 529, connection errors, and timeouts; never on other 4xx. The SDK's own retries are turned off (`max_retries=0`) so there's one retry policy, and it's tested.
6. **Durable artifacts.** Large tool outputs the model shouldn't carry in context (a full simulation transcript) are stored in an `artifacts` table keyed by run, so they survive a restart too.

## Consequences

- A crash costs at most one repeated model call (the one in flight) and at most one repeated tool execution, which idempotency keys make harmless.
- This is the same lesson as SpectrumHire's dead-letter queue and status-before-enqueue: write the intent durably, then act, then record the outcome.
- SQLite means one writer process per database file. That's the right size for one moderator process; a fleet would move the same schema to Postgres.
- Exactly-once is only as good as each side-effecting handler's use of its key. The registry can't enforce that; tests check it for every side-effecting tool.
