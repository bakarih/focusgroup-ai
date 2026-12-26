# Roadmap

FocusGroup.AI v1 is a LangGraph workflow: Python decides every step and the model never picks a tool. This roadmap adds a real agent layer beside it, built twice (hand-rolled, then on the Claude Agent SDK), with persistence, crash recovery, secure tool calling, context management, and a Critic that runs as a separate agent over A2A.

**Current status: M0–M14 built. 587 tests passing with no API key. M9 (paid smoke runs, and the first real LangSmith upload) ran on 2026-12-10: all three paths completed against the real model and their traces reached LangSmith. The runs found two bugs the fake-model tests could not; both are fixed.**

## The one story across all the frameworks

| Boundary | Protocol | Where it shows up here |
|---|---|---|
| Agent to tool | **MCP** | The SDK orchestrator consumes FocusGroup.AI's own `/mcp` server as a client |
| Agent to agent, across processes and frameworks | **A2A** | The orchestrator delegates scoring to the Pydantic AI Critic, discovered by its Agent Card |
| Agent to agent, same runtime | **In-process subagents** | Claude Agent SDK `AgentDefinition` per persona, each with a restricted tool list |

## Milestones

Built in this order. M0 came first because it was the riskiest dependency.

| Milestone | What | ADR | Status |
|---|---|---|---|
| M0 | Spike: pydantic-ai 2 + fasta2a 2.1 install beside the repo's pins; `agent_to_a2a` replaces the removed `Agent.to_a2a()` | [0006](adr/0006-a2a-critic-boundary.md) | Done |
| M1 | Hand-rolled agent loop on the Messages API: `tool_use`/`tool_result`, every stop reason, parallel tool calls, iteration and budget guards | [0001](adr/0001-hand-rolled-agent-loop.md) | Done |
| M2 | Persistence and crash recovery: SQLite append-only event log, replay-based resume, idempotency keys, retries with backoff, a real `kill -9` test | [0002](adr/0002-persistence-and-crash-recovery.md) | Done |
| M3 | Secure tool calling: registry with JSON schemas, per-agent allowlists, validation, timeouts, confirmation for side effects, untrusted-output wrapping, audit log | [0003](adr/0003-secure-tool-calling.md) | Done |
| M4 | Context management: token budget per request, truncation at insertion, append-only compaction, a measured peak | [0004](adr/0004-context-management.md) | Done |
| M5 | Moderator agent: the tools that make the loop useful (run a focus group, compute a composite, request a critique, save a recommendation) | [0001](adr/0001-hand-rolled-agent-loop.md) | Done |
| M6 | Pydantic AI Critic with a typed `Scorecard`, served over A2A with bearer auth; a client with discovery, timeouts, retries, and re-validation | [0006](adr/0006-a2a-critic-boundary.md) | Done |
| M7 | Claude Agent SDK orchestrator: persona subagents, `create_sdk_mcp_server` tools, a `PreToolUse` allowlist hook, `/mcp` as an HTTP MCP server, `resume` by session id | [0005](adr/0005-claude-agent-sdk-vs-hand-rolled.md) | Done |
| M8 | Grounded-answer eval, README | — | Done |
| M9 | Paid smoke runs: one hand-rolled moderator run, one SDK run, one live Critic over A2A. Run on 2026-12-10 for about $1.20 in total. Found and fixed: strict tool schemas carried number and length limits the API rejects; the v1 executor crashed when Claude answered with content blocks instead of a string | — | Done |
| M10 | Opt-in LangSmith tracing on every path: `.env` settings reach LangSmith; spans for the hand-rolled Moderator; the SDK orchestrator moved to `ClaudeSDKClient` and traced by LangSmith's integration; the Critic server traced through OpenTelemetry; a guide for operators. Checked once against a real LangSmith account in M9 | [0007](adr/0007-opt-in-langsmith-tracing.md) | Done |
| M11 | Second shipped example: rehearse an internal decision in front of a review committee | — | Built, not run against the real model |
| M12 | Checks and guards: one script for lint, types, tests, frontend build and secret scan, used locally and in CI; Claude settings and a guard hook | [0008](adr/0008-checks-and-guards.md) | Built |
| M13 | Coverage gate: the backend tests fail below 100% of lines and branches, and a skipped line must say why | [0010](adr/0010-coverage-gate.md) | Built |
| M14 | Scoring categories per config, used by the v1 critic, the A2A Critic (contract 2.0.0, upgrade it and the orchestrator together) and the agent tools; the decision-rehearsal example sets its own | [0009](adr/0009-scoring-categories-per-config.md) | Built, not run against the real model |

## Cut order if time runs short

1. Shrink M4 to token counting plus truncation.
2. Drop the stretch goal (tools inside the LangGraph graph).
3. Shrink M7 to the orchestrator plus one `PreToolUse` hook, with no subagents.

Never cut M1, M2, or M3.

## Stretch (not started)

- Wire the tool registry into the LangGraph executor so the reference graph can call tools too.
- Swap the Critic's in-memory A2A storage for a durable one, so a Critic restart doesn't lose tasks in flight.
- Carry a trace id across the A2A call (W3C `traceparent`), so the Moderator's trace and the Critic's trace join up.
