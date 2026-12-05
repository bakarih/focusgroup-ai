# ADR-0005: Rebuild the orchestrator on the Claude Agent SDK, and keep both

- **Status:** Accepted
- **Date:** 2026-11-18
- **Deciders:** Bakari Holmes

## Context

The hand-rolled loop ([ADR-0001](0001-hand-rolled-agent-loop.md)) shows the mechanism. The Claude Agent SDK (`claude-agent-sdk`, 0.2.184 here) is Claude Code packaged as a library: the agent loop, context management, hooks, subagents, permissions, and sessions, driving a bundled Claude Code CLI as a subprocess. The interview question is "when would you use which?", and the only honest answer comes from having built both.

## Decision

Build `backend/app/sdk_orchestrator/` with the same job as the hand-rolled Moderator:

| Concern | Hand-rolled | Agent SDK |
|---|---|---|
| Loop | `AgentRunner._drive` | `query()` / `ClaudeSDKClient` |
| Custom tools | `ToolRegistry` | `@tool` + `create_sdk_mcp_server()` (in-process MCP); each `@tool` is a thin adapter over the **same** `ToolRegistry`, so validation, confirmation, timeouts, wrapping, and audit are identical |
| The debate | `run_focus_group` calls the LangGraph simulation | The orchestrator runs it with **persona subagents** and records each turn (`start_panel`, `record_turn`) into the same artifact shape, so `request_critique` sends it to the Critic unchanged |
| Existing tools | Python function call into `simulation_runner` | FocusGroup.AI's own `/mcp` as an **HTTP MCP server** (MCP client): `get_hiring_tool_example` is allowed; `run_simulation` is disallowed because it returns the whole transcript into context |
| Least privilege | Per-agent allowlist in the registry | `allowed_tools`, `disallowed_tools`, every built-in off except `Agent` (`tools=["Agent"]`), `setting_sources=[]` so no machine settings leak in, and a `PreToolUse` hook that denies anything off the role's allowlist |
| Personas | Prompts inside the LangGraph executor | One `AgentDefinition` subagent per persona, with `tools=[]`; the hook also denies any tool for the `persona` role |
| Audit | Registry audit table | The `PreToolUse` hook writes the same audit rows |
| Persistence | Event log + replay | `resume=session_id`; the session id is written to SQLite the moment the SDK announces it |
| Idempotency keys | `{run_id}:{tool_use_id}` from the loop | `@tool` handlers don't receive the `tool_use_id`, so the `PreToolUse` hook notes it in a `CallLedger` and the handler takes it |
| Budget | `Budget` | `max_turns`, `max_budget_usd` |

The SDK version reuses the same domain functions (`compute_composite`, the Critic client), so the comparison is about the harness, not the logic.

## Consequences

- **What the SDK abstracts:** the loop, stop-reason handling, parallel tool calls, context compaction, session persistence, and permissions. Less code, and Claude Code's mature behavior.
- **What it costs:** a bundled Claude Code CLI subprocess per session (deployment, cold-start, and process-boundary concerns); less control over each request (no say in exactly what's replayed); and **no fake-LLM seam**. Tests cover the options, the hook, and the tool handlers as plain functions; the loop itself is only exercised by the paid smoke script.
- **Resume semantics differ.** The hand-rolled loop resumes from *our* event log at step granularity, with idempotency keys we control. The SDK resumes *its* session transcript; a side effect in flight at crash time is protected only if the tool handler is idempotent, which ours are, by the same key discipline ([ADR-0002](0002-persistence-and-crash-recovery.md)).
- **When to use which:** the SDK for a batteries-included agent where Claude Code's harness fits (file and shell work, fast iteration); the hand-rolled loop (or the API's Tool Runner) where you need exact control of every request, a custom persistence model, or a deployment without a CLI subprocess, as in a regulated loan-intake pipeline.
