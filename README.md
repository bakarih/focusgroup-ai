# FocusGroup.AI 🤖💬

An open-source multi-agent simulation engine built to run intense, realistic focus group debates for evaluating naming and product decisions. The architecture implements a structured **Planner-Executor-Critic** topology utilizing **LangGraph** for orchestration and **LangChain** for LLM execution components, with opt-in **LangSmith** tracing.

This platform allows users to input a core company context and test up to **5 options** against up to **5 stateful AI personas (ICPs)** that fiercely protect their distinct business interests — then produces a weighted numeric scorecard.

Two example configs ship with it: brand names for [Spectrum Hire](https://spectrumhire.ai), a multi-tool AI hiring suite, and an internal decision rehearsed in front of a review committee. Nothing about the engine is specific to either scenario. Every company context, option, and persona is just data you supply.

---

## 🏗️ Tech Stack

- **Backend:** Python 3.10+, FastAPI (asynchronous streaming via WebSockets)
- **Agent Orchestration:** LangGraph, LangChain
- **Tool Exposure:** MCP (Model Context Protocol) — the simulation engine is also callable as an MCP tool, not just over REST+WebSocket
- **Agent layer:** a hand-rolled agent loop on the Claude Messages API, rebuilt on the **Claude Agent SDK**; a **Pydantic AI** Critic served over **A2A** (fasta2a); SQLite event log for crash recovery
- **Observability & Tracing:** LangSmith, opt-in and off by default ([docs/tracing.md](docs/tracing.md)); a SQLite event log is the record of every agent run
- **Frontend:** Node.js, React (functional components, custom hooks for handling live token streams)

---

## 🛠️ System Architecture & Workflow

The simulation runs through a deterministic state machine managed by LangGraph:

1. **Planner Layer:** Receives a `SimulationConfig` and slices the session into 3 sequential evaluation phases:
   - *Phase 1: First Impressions & Domain Recognition*
   - *Phase 2: Friction, Safety, and Trust*
   - *Phase 3: The Verdict (Cross-examination debate)*
2. **Executor Layer:** Runs an iterative loop where each persona reacts to and challenges prior speakers, streaming tokens live over a WebSocket.
3. **Critic Layer:** Scores every option on the config's scoring categories (1 to 6; four by default) plus each persona's overall rating, then computes a weighted composite score in code (never left to the LLM to do the arithmetic) — outputting a structured, markdown-rendered scorecard.

```
[ SimulationConfig ] ──> [ Planner Node ] ──> [ Executor Node (loops phases 1-3) ] ──> [ Critic Node ] ──> [ Scorecard ]
```

---

## 🚀 Quick Start & Installation

### 1. Backend Setup (Python & FastAPI)

```bash
cd backend
python -m venv venv
source venv/bin/activate  # On Windows use `venv\Scripts\activate`
pip install -r requirements.txt
```

Create a `.env` file in `backend/` (see `.env.example`):

```env
ANTHROPIC_API_KEY=your-anthropic-api-key-here

# LangSmith tracing: off by default. See docs/tracing.md before turning it on.
LANGSMITH_TRACING=false
LANGSMITH_PROJECT=focusgroup-ai-simulation
LANGSMITH_API_KEY=your-langsmith-api-key-here

# Swap to claude-opus-5 for stronger debate quality, or claude-haiku-4-5 for
# cheaper/faster; any model_name in a submitted SimulationConfig overrides
# this per-request.
MODEL_NAME=claude-sonnet-5
PORT=8000
```

Start the local FastAPI development server:

```bash
uvicorn main:app --reload --port 8000
```

Run the test suite (no API key required — it runs entirely against a fake LLM):

```bash
pytest
```

To run every check CI runs (lint, types, tests, frontend build, secret scan), install the development requirements and the frontend packages once, then use the script from the repo root:

```bash
pip install -r backend/requirements-dev.txt    # in the same venv
(cd frontend && npm ci)
scripts/checks.sh                              # or name some: scripts/checks.sh ruff mypy
```

The test check also fails if any backend line or branch isn't run by a test, and names it ([ADR-0010](docs/adr/0010-coverage-gate.md)). Plain `pytest` skips that part.

The secret scan needs [gitleaks](https://github.com/gitleaks/gitleaks#installing); without it that one check is reported as skipped.

### 2. Frontend Setup (Node.js & React)

```bash
cd frontend
npm install
npm start
```

Configure `frontend/.env` from `.env.example` if your backend isn't on `localhost:8000`.

---

## ⚙️ Configuration Model

A `SimulationConfig` is just:

- `company_context` — free text describing the company/product.
- `framework_description` — free text describing what's being evaluated.
- `candidates` — 2 to **5** options under evaluation.
- `personas` — 1 to **5** ICPs (Ideal Customer Profiles), each with a `name`, `description`, and a `weight`. Weights don't need to sum to 1 or 100 — they're auto-normalized (e.g. `45/35/20` → `0.45/0.35/0.20`), and a `config-normalized` event reports the conversion.
- `scoring_categories` — optional: 1 to **6** categories the critic scores every option on, each with an `id` (lowercase letters, digits and underscores, unique), a `label`, and a `description` of what a high score means. The web form has an editor for them. Leave it out for the default four (`scope_coverage`, `corporate_safety`, `modern_edge`, `storytelling_value`), which were written for names. The Moderator and the SDK orchestrator can set them too ([ADR-0009](docs/adr/0009-scoring-categories-per-config.md)).

Two shipped examples let you see a full run without writing a config by hand:

- **Brand names:** the "Load hiring-tool example" button in the UI (or `GET /api/examples/hiring-tool`) loads the Spectrum Hire scenario.
- **Decision rehearsal:** the "Load decision-rehearsal example" button (or `GET /api/examples/decision-rehearsal`) loads an invented software company choosing how to handle a growing support backlog, argued by finance, engineering, customer support, and security/legal roles.

The decision rehearsal surfaces likely objections so you can prepare for them. It does not predict what real people will decide. It sets its own scoring categories (feasibility, cost and payback, risk, speed of impact), where 10 is always the good end, so a 10 for risk means low risk.

---

## 🔌 MCP Support

The simulation engine is exposed as an [MCP](https://modelcontextprotocol.io) server, mounted on the same FastAPI app at `/mcp`, alongside — not instead of — the REST+WebSocket API. Any MCP-aware client (Claude Code, Claude Desktop, etc.) can point at `http://127.0.0.1:8000/mcp` and get three tools:

- **`run_simulation(config)`** — takes a `SimulationConfig` and blocks until the full three-phase debate finishes, returning the scorecard, its markdown table, and the full turn-by-turn transcript. Progress (phase start/complete, and each persona turn) is reported via MCP progress notifications as the run proceeds.
- **`get_hiring_tool_example()`** — returns the shipped Spectrum Hire example config, ready to hand straight to `run_simulation`.
- **`get_decision_rehearsal_example()`** — returns the shipped decision-rehearsal config (a support-backlog proposal in front of a review committee), also ready for `run_simulation`. It surfaces likely objections to prepare for; it does not predict what real people will decide.

This reuses the exact same graph as the REST+WebSocket path (`app/services/simulation_runner.py` is the shared seam) — nothing about the Planner/Executor/Critic logic differs between the two; only how progress is reported does (MCP progress notifications vs. WebSocket events).

**Two things to know:**
- An MCP tool call is a single request/response, not a stream — `run_simulation` blocks for the whole run (seconds to a couple of minutes depending on config size and model). For a live, token-by-token view, use the WebSocket API instead.
- The MCP SDK's default DNS-rebinding protection only allows the `Host` header to match `127.0.0.1` (the value passed to `streamable_http_app()`) — connect to `http://127.0.0.1:8000/mcp`, not `http://localhost:8000/mcp`, or pass `transport_security` in `app/mcp_server.py` if you need a different host.

---

## 🧠 Agent Layer

v1 above is a *workflow*: Python decides every step. The agent layer adds a **Moderator** that chooses its own tools to turn a goal ("pick the strongest name for this suite") into a focus-group run, an independent critique, and a saved recommendation. It's built twice, beside the v1 graph rather than inside it:

| | Hand-rolled (`backend/app/agent/`) | Claude Agent SDK (`backend/app/sdk_orchestrator/`) |
|---|---|---|
| Loop | Messages API loop: every stop reason, parallel tool calls, budgets | `ClaudeSDKClient` with persona **subagents** that run the debate |
| Tools | `ToolRegistry`: allowlists, strict schemas, validation, confirmation for side effects, timeouts, untrusted-output wrapping, audit log | The same registry behind `create_sdk_mcp_server`, plus a `PreToolUse` allowlist hook, plus FocusGroup.AI's own `/mcp` as an **MCP client** |
| Crash recovery | Append-only SQLite event log; resume by replay; idempotency keys | `resume=session_id`, saved the moment the SDK announces it |

Both hand scoring to the **Critic**: a Pydantic AI agent with a typed, bounded `Scorecard`, served over **A2A** by fasta2a with bearer auth. The orchestrator discovers it by its Agent Card, sends scoring as A2A tasks, and re-validates what comes back.

Upgrade the Critic and the orchestrator together. The contract between them is at version 2.0.0, and the orchestrator refuses a Critic with a different major version before sending it any work. Orchestrators from before 2.0.0 don't check: against a 2.0.0 Critic they fail only after several paid attempts.

```bash
cd backend
CRITIC_A2A_TOKEN=dev-secret uvicorn --factory app.critic.server:create_app --port 8001   # the Critic (needs ANTHROPIC_API_KEY)
python -m app.agent.cli run "Pick the strongest name for the Spectrum Hire suite"      # asks before saving anything
python -m app.agent.cli resume <run_id>                                                   # after a crash or kill -9
python -m app.agent.cli show <run_id>                                                     # event log + audit rows
```

Every test runs against fake models, with no API key: `pytest` covers the loop, every stop reason, budgets, retries, a real `kill -9` mid-tool and resume, the tool-security pipeline, prompt-injection flagging, context compaction, the Critic over a real A2A server, the SDK hooks and options, the real SDK client against a fake CLI, the spans each path emits, and a grounded-answer eval. The paid smoke runs (the hand-rolled Moderator, the Agent SDK orchestrator, and a live Critic over A2A) were run once, on 2026-12-10. GitHub Actions runs `scripts/checks.sh` on every pull request and on pushes to `main` ([tests.yml](.github/workflows/tests.yml)): that suite with a 100% coverage gate on the backend, ruff, mypy, the frontend build and a gitleaks secret scan. It has no secrets and never runs the paid scripts.

Design decisions: [docs/adr/](docs/adr/README.md). Status: [docs/roadmap.md](docs/roadmap.md). Architecture: [docs/architecture.md](docs/architecture.md).

---

## 📊 Scorecard Structure

One row per option: a 1-10 score for each of the config's scoring categories, then the composite. With the default categories:

| Option | Scope Coverage (1-10) | Corporate Safety (1-10) | Modern Edge (1-10) | Storytelling Value (1-10) | Final Composite Score |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Option A** | *Score* | *Score* | *Score* | *Score* | **Weighted Total** |
| **Option B** | *Score* | *Score* | *Score* | *Score* | **Weighted Total** |

Composite score = `Σ (persona rating × normalized persona weight)`. The category scores don't enter into it.

In results, each option's `vectors` is keyed by category id, and the markdown table uses the ids as column headers. Category scores can only be compared between runs that use the same categories.

---

## 📈 Tracing with LangSmith (opt-in)

Tracing is **off by default**. To turn it on, set `LANGSMITH_TRACING=true` and your own `LANGSMITH_API_KEY` in `backend/.env`, then run `python -m app.tracing` to confirm. Traces go to your LangSmith account, and they contain the full prompts, transcripts, and memos of your runs.

| Path | Traced when on? |
|---|---|
| v1 simulation (REST, WebSocket, `/mcp`) | Yes: graph transitions between Planner, Executor, and Critic, and every model call |
| Hand-rolled Moderator | Yes: model calls, each tool call with its decision, the A2A call to the Critic |
| Agent SDK orchestrator | Yes: the conversation, each model turn, each tool call, each persona subagent |
| Critic server | Yes: each scoring task, its model calls, and any retry the output validator forced |

Setup, what each trace shows, privacy, and troubleshooting: **[docs/tracing.md](docs/tracing.md)**. It has been checked once against a real LangSmith account, on 2026-12-10, so report anything that looks different.

---

## ⚠️ Known v1 Limitations

This is a first open-source drop, intentionally minimal:

- **No auth on the v1 API or `/mcp`.** Anyone who can reach them can start a simulation. (The A2A Critic requires a bearer token.)
- **No persistence for v1 sessions.** REST/WebSocket session state lives in an in-memory dict — restarting the backend loses them. (Agent-layer runs persist in SQLite and resume after a crash; the Critic's A2A task store is in memory.)
- **No Docker setup yet.** Contributions welcome — see below.
- A WebSocket client that connects after a session starts replays the full event log first, then streams live; a client that disconnects and reconnects gets the same replay-then-live behavior, but there's no reconnect/backoff logic built into the frontend yet.

---

## 🤝 Contributing

Contributions are welcome! Please open an issue or submit a pull request for updates to the graph/state routing, additional evaluation vectors, persistence, auth, Docker, or frontend/dashboard enhancements.

## License

MIT — see [LICENSE](./LICENSE).
