# Tracing with LangSmith

This guide is for anyone running FocusGroup.AI from a clone, including the Claude Agent SDK orchestrator. The design decision behind it is [ADR-0007](adr/0007-opt-in-langsmith-tracing.md).

**The short version:** tracing is off unless you turn it on, it uses your own LangSmith account and key, and it uploads the full text of your runs. Every path is traced when it's on: the v1 simulation, the hand-rolled Moderator, the Agent SDK orchestrator, and the Critic server.

## Read this first: what a trace contains

A trace is a copy of the run, stored by LangSmith (a third-party service). It includes:

- every prompt, including your company context and persona descriptions
- the full debate transcript
- every tool call's arguments and output, including the recommendation memo

If any of that is confidential, leave tracing off. Nothing is sent anywhere while it's off.

Traces go to the account that owns the API key you set. The project's maintainer never sees your traces, and there is no shared key.

## What is traced

| You run | What you see in LangSmith |
|---|---|
| The v1 simulation (REST, WebSocket, or the `/mcp` tool) | The LangGraph run: Planner, Executor, Critic nodes and each model call |
| The hand-rolled Moderator (`python -m app.agent.cli run ...`) | One trace per run, named `moderator run`: each model call, each tool call with its decision (`allowed`, `denied`, `declined`, `timeout`, ...), and the A2A call to the Critic |
| The Agent SDK orchestrator (`scripts/smoke_sdk.py`) | One trace per run, named `sdk run`: the conversation, each model turn, each tool call (built-in, `/mcp`, and the local tools), and each persona subagent |
| The Critic server | One trace per scoring task, named `invoke_agent focusgroup-critic`: each model call, and each retry the output validator forced |

**Checked once against a real LangSmith account, on 2026-12-10** (free Developer plan, Azure US region). One hand-rolled Moderator run, one Agent SDK run, and the Critic calls they made all arrived with the names and nesting described here. The v1 simulation was seen as the `LangGraph` subtree of a Moderator run, not as a standalone REST or WebSocket run. One check is a small sample, so report anything that looks different.

## Turn it on

1. **Create a LangSmith account** at [smith.langchain.com](https://smith.langchain.com) and make an API key (Settings → API Keys).

   The free Developer plan is enough for this project. As of December 2026 it listed $0, one seat, 5,000 traces a month, and 14-day retention. One Moderator run or one simulation is roughly one trace. Check the [pricing page](https://www.langchain.com/pricing) for current terms.

2. **Put three lines in `backend/.env`** (the file is gitignored; never commit it):

   ```env
   LANGSMITH_TRACING=true
   LANGSMITH_API_KEY=<your key>
   LANGSMITH_PROJECT=focusgroup-ai-simulation
   ```

   The older names (`LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, `LANGCHAIN_PROJECT`) work too. A variable exported in your shell wins over `.env`.

3. **Check it, without sending anything:**

   ```bash
   cd backend
   python -m app.tracing
   ```

   It prints `tracing: on, project 'focusgroup-ai-simulation'`, or `tracing: off (...)` with the reason. It never prints the key.

Then run something. Each process reads the settings once at startup, so restart anything that was already running.

```bash
cd backend
uvicorn main:app --port 8000                                                   # v1 API and /mcp
python -m app.agent.cli run "Pick the strongest name for the Spectrum Hire suite"   # hand-rolled Moderator
CRITIC_A2A_TOKEN=dev-secret uvicorn --factory app.critic.server:create_app --port 8001   # Critic
python scripts/smoke_sdk.py "Pick the strongest name"                          # Agent SDK orchestrator
```

Open the project in LangSmith. A Moderator run appears as `moderator run` and an SDK run as `sdk run`, each with its `run_id` in the metadata. That is the same id `python -m app.agent.cli show <run_id>` takes, so you can go from a trace to the SQLite record and back.

## The SDK orchestrator

`scripts/smoke_sdk.py` is traced as soon as the three lines above are in `backend/.env`. There is nothing else to set.

### What the trace looks like

```
sdk run                          ours: goal, run_id, resumed; ends with status, session id, cost
└─ claude.conversation           LangSmith's integration: the prompt and system prompt
   ├─ claude.assistant.turn      one per model turn
   ├─ mcp__local__start_panel    one per tool call, with its arguments and result
   ├─ Agent                      a persona subagent, with its own turns underneath
   └─ ...
```

The tests cover the root span, the conversation, model turns, and tool calls. Subagent nesting is LangSmith's own; on the real run each persona appeared as an `Agent` span with a `persona-<id>` span under it.

A resumed run (`--resume <run_id>`) is a new trace with `resumed: true` and the same `run_id`.

### Tracing your own script

If you drive the orchestrator from your own code, it takes two calls, in this order:

```python
from app.sdk_orchestrator.options import build_options
from app.sdk_orchestrator.runner import run_sdk
from app.sdk_orchestrator.tracing import instrument_agent_sdk
from app.tracing import configure_tracing

instrument_agent_sdk(configure_tracing("sdk"))   # 1. before anything builds options

result = await run_sdk(goal, store=store, options_factory=...)   # 2. build_options() is called in here
```

Three things to know:

- **Order matters.** `instrument_agent_sdk()` must run before `build_options()`. LangSmith wraps each tool handler when the tool is created, so tools built earlier are traced as calls but anything they do inside isn't nested under them.
- **It does nothing when tracing is off.** With `LANGSMITH_TRACING` unset or false, the SDK's classes are not touched.
- **Keep the default transport.** LangSmith's integration traces the SDK's `ClaudeSDKClient` class, which is what `run_sdk` uses by default. If you pass your own `query_fn` built on the SDK's `query()` function, you get the `sdk run` span and nothing under it.

### What is not in an SDK trace

- **Our allowlist decisions.** LangSmith shows that a tool call was attempted. Whether our `PreToolUse` hook allowed or denied it is in the audit table: `python -m app.agent.cli show <run_id>`.
- **The API key.** `ClaudeAgentOptions.env` carries `ANTHROPIC_API_KEY` to the CLI subprocess. A test checks it never reaches a span.
- **The Critic's side of `request_critique`.** That is a separate trace (see below).

## The Critic server

The Critic is traced as soon as the three lines are in the `backend/.env` it starts from. Pydantic AI emits OpenTelemetry spans and LangSmith's span processor uploads them, which is why `requirements.txt` includes `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`. If you installed before those were added, run `pip install -r requirements.txt` again; without them the Critic logs a warning and runs untraced.

Each scoring task is one trace: the agent run, each model call, and a second model call whenever the output validator rejected a scorecard and asked again. The spans hold the full critique request, transcript included. They never hold the A2A bearer token.

The Critic uses its own OpenTelemetry tracer provider. If you already run OpenTelemetry in the same process, your setup is not replaced.

## Known limits

- **The orchestrator and the Critic are separate traces.** They are separate processes, and nothing carries a trace id across the A2A call yet. The Moderator's or the SDK run's trace shows the call out (how long it took, the scorecard that came back); the Critic's own trace shows the inside. Match the two by time.
- **Resuming a run starts a new trace.** The resumed trace has `resumed: true` and the same `run_id` in its metadata. Steps replayed from the event log are not re-run, so they don't appear again.
- **The event log is the record, not the trace.** Crash recovery, the audit trail, and the grounded eval read SQLite. If LangSmith is down or you're past retention, nothing is lost.
- **Tracing fails open.** If LangSmith can't be reached, the run continues and the upload errors are logged. (Checked locally by pointing the client at a dead port: runs finished normally.) Two side effects:
  - The Critic retries its unsent spans when the process exits, so shutdown took about 8 seconds longer in that test.
  - LangSmith's own error lines include a masked form of your key, the first few and last two characters, so trim them before pasting logs anywhere public.

## Troubleshooting

| What you see | Cause | Fix |
|---|---|---|
| `tracing is off: LANGSMITH_TRACING is true but LANGSMITH_API_KEY is missing or still the placeholder` | You copied `.env.example` and didn't replace the key | Paste your key into `backend/.env`, or set `LANGSMITH_TRACING=false` |
| `python -m app.tracing` says on, but nothing appears in LangSmith | The process was started before you edited `.env`, or you're looking at a different project | Restart the process; check `LANGSMITH_PROJECT` |
| `401` or `403` errors from LangSmith in the logs | The key is wrong, revoked, or for another region | Make a new key, or set the region. The address bar in LangSmith shows your region: `eu.smith.langchain.com` needs `LANGSMITH_ENDPOINT=https://eu.api.smith.langchain.com`, and `azure.smith.langchain.com` needs `LANGSMITH_ENDPOINT=https://azure.api.smith.langchain.com`. Export it in your shell (it isn't read from `.env`) |
| `python -m app.tracing` says off but `.env` says true | A shell variable is overriding `.env` | `echo $LANGSMITH_TRACING $LANGCHAIN_TRACING_V2`, then `unset` it |
| An SDK run shows `sdk run` with nothing under it | `instrument_agent_sdk()` wasn't called, or a custom `query_fn` bypasses `ClaudeSDKClient` | See "Tracing your own script" |
| `sdk: tracing setup failed; SDK turns will be untraced` | LangSmith's Agent SDK integration raised, most likely after an upgrade of `langsmith` or `claude-agent-sdk` | The run still works. Report the traceback from the log |
| `critic: tracing is on but OpenTelemetry isn't installed` | The two OpenTelemetry packages are missing | `pip install -r requirements.txt` |
| Tests don't produce traces | By design: `tests/conftest.py` forces tracing off | Nothing to fix |

## Turn it off

Set `LANGSMITH_TRACING=false` in `backend/.env` (or delete the line) and restart. To remove what was already uploaded, delete the project or its traces in the LangSmith UI.
