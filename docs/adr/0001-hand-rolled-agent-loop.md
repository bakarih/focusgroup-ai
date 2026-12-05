# ADR-0001: A hand-rolled agent loop on the Messages API

- **Status:** Accepted
- **Date:** 2026-11-18
- **Deciders:** Bakari Holmes

## Context

FocusGroup.AI v1 is a workflow, not an agent. The LangGraph graph runs Planner → Executor → Critic in a fixed order, and the model never chooses an action. The target role asks for engineers who have personally built agents and can explain the loop, crash recovery, and tool selection from first principles. A framework that hides the loop would also hide the parts that need explaining.

The Anthropic Python SDK has a beta Tool Runner (`client.beta.messages.tool_runner`) that drives the loop for you. It's the right default for most production code. It isn't the right default for this milestone, because the loop itself is what's being built and examined.

## Decision

Build a **Moderator agent** on a manual loop over the Messages API (`backend/app/agent/loop.py`):

1. Send `system`, `tools`, and `messages`. Append the response's content blocks back **unchanged** (thinking blocks included), so the history stays append-only.
2. Branch on `stop_reason`:
   - `tool_use`: run **every** `tool_use` block in the response concurrently, and return **all** `tool_result` blocks in **one** user message, in the order the calls were made.
   - `end_turn`: done; the final text is the answer.
   - `pause_turn`: append the paused turn and call again.
   - `max_tokens`: fail the run as truncated. Never run a tool call that may be cut off.
   - `refusal`: fail the run and record `stop_details.category`.
3. Guard termination with a `Budget`: maximum iterations, maximum tool calls, maximum total tokens, and maximum wall-clock time. Whichever trips first stops the run with a named reason.
4. Talk to the model through an `LLMClient` protocol. `AnthropicLLM` is the real one; `FakeLLM` scripts responses for tests.

**Model defaults** (all in `app/config.py`, overridable by env): `claude-opus-5-5` with adaptive thinking and an explicit `effort` (default `medium`), plus server-side refusal fallbacks (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`). Opus 5.5 rejects forced `tool_choice`, so the loop uses `auto` and steers with the system prompt; tools are declared `strict: true` so their inputs always match the schema.

**The Moderator's tools** turn the loop into something useful:

| Tool | Kind | What it does |
|---|---|---|
| `get_example_config` | read-only | Returns the shipped Spectrum Hire config |
| `run_focus_group` | read-only (costly) | Runs the existing LangGraph simulation through `simulation_runner` and stores the transcript as a durable artifact |
| `compute_composite` | deterministic | The weighted composite, in code, never left to the model |
| `request_critique` | remote | Sends the stored transcript to the Critic over A2A ([ADR-0006](0006-a2a-critic-boundary.md)) |
| `save_recommendation` | **side effect** | Writes a recommendation memo; needs confirmation and is idempotent |

## Consequences

- Every line of the loop is ours to explain and to test. The cost is code the Tool Runner would have given us for free; [ADR-0005](0005-claude-agent-sdk-vs-hand-rolled.md) compares the two directly.
- The loop never forces a tool call, so a prompt-steered model can still answer without calling one. The Moderator's prompt names the tools it should use, and the eval in M8 checks the answer is grounded.
- Because `run_focus_group` reuses `simulation_runner`, the REST, WebSocket, MCP, and agent paths all share one engine.
