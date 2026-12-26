# Architecture Decision Records

Each ADR records one load-bearing decision: Status / Context / Decision / Consequences.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-hand-rolled-agent-loop.md) | A hand-rolled agent loop on the Messages API, beside the LangGraph workflow | Accepted |
| [0002](0002-persistence-and-crash-recovery.md) | An append-only SQLite event log; resume by replay; idempotency keys on every side effect | Accepted |
| [0003](0003-secure-tool-calling.md) | A tool registry that validates, allowlists, times out, confirms, wraps, and audits every call | Accepted |
| [0004](0004-context-management.md) | Context as a budget: truncate at insertion, compact append-only, measure the peak | Accepted |
| [0005](0005-claude-agent-sdk-vs-hand-rolled.md) | Rebuild the orchestrator on the Claude Agent SDK and keep both | Accepted |
| [0006](0006-a2a-critic-boundary.md) | The Critic is a separate Pydantic AI agent behind an A2A boundary | Accepted |
| [0007](0007-opt-in-langsmith-tracing.md) | Opt-in LangSmith tracing on every path; the event log stays the record | Accepted |
| [0008](0008-checks-and-guards.md) | One checks script for local and CI; a settings deny list and a guard hook for AI assistants | Accepted |
| [0009](0009-scoring-categories-per-config.md) | Each config sets its own scoring categories; the original four are the default | Accepted |
| [0010](0010-coverage-gate.md) | The backend tests fail below 100% line and branch coverage | Accepted |
