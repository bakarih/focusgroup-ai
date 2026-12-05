# ADR-0006: The Critic is a separate Pydantic AI agent behind an A2A boundary

- **Status:** Accepted
- **Date:** 2026-11-18
- **Deciders:** Bakari Holmes

## Context

Scoring is the part of FocusGroup.AI that most needs to be independent: a different prompt, possibly a different model or team, and an output that must be strictly typed because code computes the composite from it. v1's Critic is a LangGraph node with a loosely typed schema (`dict[str, int]`, no 1–10 bounds, no check that candidate names match).

Three ways to connect a second agent:

| Option | Use it when |
|---|---|
| **In-process subagent** (SDK `AgentDefinition`) | Same runtime, same team, same deploy; the subagent is a role, not a service |
| **MCP tool** | The callee is a capability with no goals of its own: call it, get a result |
| **A2A** | The callee is an agent with its own judgment, model, framework, auth, and timeline, owned and deployed separately |

## Decision

The Critic is an **A2A agent** (`backend/app/critic/`):

1. **Pydantic AI agent with a typed output.** `output_type=Scorecard`: every vector score is an `int` bounded 1–10, persona ratings are bounded 1–10, and an output validator raises `ModelRetry` if the candidate names or persona ids don't match the request exactly. Pydantic AI re-asks the model with the error (`retries=2`; Pydantic AI 2 renamed `output_retries`).
2. **Served with fasta2a** (`agent_to_a2a`, 2.1.1). Pydantic AI 2 removed `Agent.to_a2a()`; this is its replacement. The Agent Card is at `/.well-known/agent-card.json` and advertises one skill, `score-focus-group`, plus a bearer security scheme.
3. **Auth.** A middleware requires `Authorization: Bearer <CRITIC_A2A_TOKEN>` on every JSON-RPC call; the Agent Card stays public so discovery works. The server refuses to start without a token (fail closed).
4. **The request is JSON in a text part.** fasta2a's Pydantic AI bridge doesn't accept `data` parts as input yet. The structured result comes back as a `data` part artifact: `{"result": <Scorecard>}` with its JSON schema in the metadata.
5. **The client re-validates.** Types don't cross the wire: the orchestrator gets JSON, not a `Scorecard`. `CriticClient` parses the artifact into `Scorecard` and checks it against the request again. It never trusts the remote agent's validation.
6. **Failure handling in `CriticClient`:**
   - Discovery checks the card has the skill and a JSON-RPC interface before any task is sent.
   - `message/send` returns a task in `submitted`; the client polls `tasks/get` with a deadline.
   - On timeout it sends `tasks/cancel` (best effort) and raises.
   - It retries with backoff on transport errors, timeouts, `failed` tasks, and invalid scorecards, up to `max_attempts`, each attempt a new task.
   - It fails fast, with no retry, on 401/403 and on `rejected`.

## Consequences

- The Critic can be rebuilt in any framework, or replaced by another team's agent, as long as it serves the same card and artifact shape.
- The Critic's task storage is in memory (fasta2a's default). A Critic restart loses tasks in flight; the client sees `tasks/get` fail and retries with a new task. A durable `Storage` is on the stretch list.
- Two processes means two failure domains. The orchestrator treats every A2A failure as a tool error ([ADR-0003](0003-secure-tool-calling.md)), so the Moderator can fall back to `compute_composite` on the simulation's own scorecard.
