# Architecture

## v1: the reference workflow (unchanged)

```
SimulationConfig ──► simulation_runner ──► LangGraph: planner ──► executor (loops phases) ──► critic ──► scorecard
                          ▲        ▲
              REST + WebSocket    MCP tool at /mcp
```

State lives in a `SimulationState` TypedDict that nodes change in place, in an in-memory `SESSIONS` dict. There's no checkpointer, and Python decides every step.

## The agent layer (this branch)

```
                         ┌───────────────────────── backend/app/agent ─────────────────────────┐
  goal ──► AgentRunner ──┤ loop.py      Messages API loop, stop reasons, Budget               │
           (Moderator)   │ llm.py       LLMClient protocol: AnthropicLLM | FakeLLM            │
                         │ retry.py     backoff + jitter, retryable errors only               │
                         │ store.py     SQLite: runs, events (append-only), artifacts, audit  │
                         │ tools.py     ToolRegistry: allowlist → validate → confirm →         │
                         │              timeout → wrap untrusted output → audit               │
                         │ context.py   token estimate, compaction, transcript budget         │
                         │ moderator_tools.py   the five Moderator tools + allowlists        │
                         └───────────┬─────────────────────────────┬─────────────────────────┘
                                     │ run_focus_group             │ request_critique
                                     ▼                             ▼
                       simulation_runner (v1 graph)     CriticClient ──A2A (JSON-RPC, bearer)──►  Critic process
                                                                                                 backend/app/critic
                                                                                                 Pydantic AI agent,
                                                                                                 output_type=Scorecard,
                                                                                                 served by fasta2a

  goal ──► SDK orchestrator (backend/app/sdk_orchestrator)
           Claude Agent SDK (ClaudeSDKClient): persona subagents debate; turns recorded with start_panel / record_turn
             mcp_servers = { focusgroup: HTTP → /mcp (v1),  local: create_sdk_mcp_server(start_panel, record_turn, compute_composite, request_critique, save_recommendation) }
             agents      = { one AgentDefinition per persona, no tools }
             hooks       = { PreToolUse: allowlist + audit }
             resume      = session id stored in the same SQLite file
```

## Scoring categories and the Critic's contract ([ADR-0009](adr/0009-scoring-categories-per-config.md))

`SimulationConfig.scoring_categories` says what the critic scores: 1 to 6 `{id, label, description}`, or the default four when left out. The defaults are defined once, in `app/models/simulation_config.py`. The composite comes only from the persona ratings and weights.

| Where | How the categories are used |
|---|---|
| v1 critic node | Listed in the prompt. Every option needs a 1-10 score for every category or the run ends in an `error` event; other categories the model returns are dropped. `vectors` is a dict keyed by id, and `scorecard-ready` also carries `scoring_categories` |
| A2A request | `CritiqueRequest.scoring_categories`, inside the data tags |
| A2A scorecard | `vectors` is a list of `{category_id, score}`. The Critic's output validator and the client both require exactly the requested ids |
| Agent tools | `run_focus_group` and `start_panel` take them; an empty list means the default four |

The contract version (`CONTRACT_VERSION` in `app/critic/scorecard.py`, 2.0.0) is on the Agent Card. The client refuses a different major version at discovery. Clients from before 2.0.0 have no such check, so upgrade the Critic and the orchestrator together.

## Where state lives now

| State | Where | Survives a restart? |
|---|---|---|
| Agent run: every model response, tool call, result | `events` table, append-only | Yes |
| Large tool outputs (transcripts) | `artifacts` table | Yes |
| Tool-call decisions | `audit` table | Yes |
| SDK session id | `sdk_sessions` table | Yes |
| Critic A2A tasks | fasta2a `InMemoryStorage` in the Critic process | No (client retries) |
| v1 WebSocket sessions | `SESSIONS` dict | No (unchanged) |

## Tracing (opt-in, [ADR-0007](adr/0007-opt-in-langsmith-tracing.md))

Off by default. With `LANGSMITH_TRACING=true` and the operator's own `LANGSMITH_API_KEY`, each process calls `app.tracing.configure_tracing()` once at startup, which copies the tracing settings from `backend/.env` into the environment LangSmith reads. The SDK orchestrator and the Critic each add one integration of their own, and only when tracing is on.

| Path | Traced by | Where |
|---|---|---|
| v1 LangGraph (REST, WebSocket, `/mcp`) | LangChain's built-in tracing | — |
| Hand-rolled Moderator | `wrap_anthropic` (model calls), `@traceable` on the run, on `ToolRegistry.execute`, and on `CriticClient.score` | `app/agent/` |
| Agent SDK orchestrator | A `sdk run` root span with our `run_id`, and LangSmith's Agent SDK integration on `ClaudeSDKClient` for model turns, tool calls, and subagents | `app/sdk_orchestrator/tracing.py`, `runner.py` |
| Critic server | Pydantic AI's OpenTelemetry spans on the Critic's own tracer provider, uploaded by LangSmith's span processor | `app/critic/tracing.py` |

The event log is still the record; a trace is a view of it. The orchestrator (either one) and the Critic produce separate traces. Tracing has been checked once against a real LangSmith account, on 2026-12-10. Setup, privacy, and troubleshooting: [tracing.md](tracing.md).

## Checks and guards ([ADR-0008](adr/0008-checks-and-guards.md))

- `scripts/checks.sh` runs ruff, mypy, pytest, the frontend build and a gitleaks scan. GitHub Actions calls the same script. Its pytest check fails below 100% line and branch coverage of the backend ([ADR-0010](adr/0010-coverage-gate.md)).
- `.claude/settings.json` denies merging, pushing to `main`, and reading `.env` files; `.claude/hooks/guard_bash.py` checks each shell command for the same things, and stops one from overwriting an existing `.env`. It guards against mistakes and is not a security boundary.

## Running it

```bash
cd backend
# Critic, as its own process. It refuses to start without CRITIC_A2A_TOKEN, and its
# worker opens the model provider at startup, so it needs ANTHROPIC_API_KEY too.
CRITIC_A2A_TOKEN=dev-secret uvicorn --factory app.critic.server:create_app --port 8001
# Main app (REST, WebSocket, /mcp)
uvicorn main:app --port 8000
# Hand-rolled Moderator
python -m app.agent.cli run "Pick the strongest name for the Spectrum Hire suite"
python -m app.agent.cli resume <run_id>
python -m app.agent.cli show <run_id>
# Agent SDK orchestrator (paid)
python scripts/smoke_sdk.py "Pick the strongest name"
python scripts/smoke_sdk.py --resume <run_id>
```

See [roadmap.md](roadmap.md) for status and [adr/](adr/README.md) for the decisions.
