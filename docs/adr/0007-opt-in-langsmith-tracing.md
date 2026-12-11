# ADR-0007: Opt-in LangSmith tracing; the event log stays the record

- **Status:** Accepted. The SDK-orchestrator and Critic-server parts were signed off on 2026-12-05 (see "Decisions (a) and (b)").
- **Date:** 2026-12-04, amended 2026-12-05
- **Deciders:** Bakari Holmes

## Context

The README says LangSmith gives "full production-grade observability". That was only ever true for the v1 LangGraph path, and only by accident:

- `Settings` reads `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, and `LANGCHAIN_PROJECT` from `backend/.env`, but pydantic-settings doesn't export `.env` into `os.environ`, and LangChain only reads `os.environ`. Tracing came on only if the variables were exported in the shell.
- The agent layer (the hand-rolled Moderator, the Agent SDK orchestrator, the Critic) had no tracing at all.
- `.env.example` shipped with tracing set to `true` and a placeholder key.

The project is open source. Anyone who clones it runs it with their own keys, and a trace holds full prompts, persona transcripts, and recommendation memos.

## Decision

1. **Tracing is off by default and opt-in per operator.** One switch, `LANGSMITH_TRACING=true`, plus the operator's own `LANGSMITH_API_KEY`. Traces go to that operator's LangSmith account. There is no shared key and nothing is sent anywhere unless the operator turns it on. The older `LANGCHAIN_*` names still work.
2. **The SQLite event log stays the source of truth** ([ADR-0002](0002-persistence-and-crash-recovery.md)). Resume, audit, and the grounded eval read the event log. LangSmith is a viewer on top of it: timing, nesting, and a UI. Nothing in the system reads a trace back.
3. **One function, called once per process:** `app.tracing.configure_tracing(component)`. Each entry point calls it (`main.py`, the Moderator CLI, the Critic's `create_app`, the smoke scripts). It copies the tracing settings from `Settings` into `os.environ`, which is what LangSmith and LangChain read. That fixes the `.env` bug for every path at once. It returns a `TracingStatus`; the two components that need more than environment variables (the SDK orchestrator and the Critic) take that status and set up their own integration, in `app/sdk_orchestrator/tracing.py` and `app/critic/tracing.py`.
4. **A placeholder or missing key means off.** If tracing is requested but the key is empty or still the example placeholder, tracing is forced off with a warning. An operator who copies `.env.example` and forgets the key gets a clear message, not a stream of 401s.
5. **Fail open.** Tracing must never break a run. A failure to set up an integration is logged and the run goes on untraced.
6. **Tests never trace.** `tests/conftest.py` forces tracing off before `app.config` is imported, so a developer's real key in `.env` can't upload test data.
7. **What gets a span:**

   | Path | How | What you see |
   |---|---|---|
   | v1 LangGraph | LangChain's built-in tracing, once the env is set | Planner, Executor, Critic nodes; every model call |
   | Hand-rolled Moderator | `wrap_anthropic` on the client; `@traceable` on the run and on `ToolRegistry.execute`; a span on `CriticClient.score` | One trace per run: model calls, each tool call with its decision (`allowed`, `denied`, `declined`, ...), the A2A call |
   | Agent SDK orchestrator | LangSmith's Agent SDK integration on `ClaudeSDKClient`, under our own `sdk run` span (decision a) | One trace per run: the conversation, each model turn, each tool call, each persona subagent |
   | Critic server | Pydantic AI's OpenTelemetry spans through LangSmith's span processor (decision b) | One trace per scoring task: the agent run, each model call, each retry the output validator forced |

8. **Span inputs are chosen, not dumped.** Tool spans record the tool name, its arguments, the decision, and the wrapped output. They never serialize the `ToolContext`, the store, or a client object, so no API key or database handle can end up in a trace.

## Decisions (a) and (b)

AGENTS.md says a new dependency or a load-bearing change is a planning decision. These two were raised on 2026-12-04 and signed off on 2026-12-05.

**(a) The SDK orchestrator is traced by switching the runner to `ClaudeSDKClient`.** LangSmith's `configure_claude_agent_sdk()` patches `ClaudeSDKClient`. The runner used to call `query()`, which uses a different internal client and is not traced.

| Option | Effect |
|---|---|
| **Chosen: the runner's default transport is `ClaudeSDKClient`** | `client_query()`, a small async generator (connect, `query`, `receive_response`, always disconnect), replaces `query()` as the default `query_fn`. The official integration then traces model turns, tool calls, and subagents. The fake-`query_fn` test seam is unchanged. |
| Rejected: keep `query()` and hand-write spans | No change to how the SDK is called, but only the run and our own tool adapters would be traced: no model turns, no subagents, no remote MCP call. |

How it is built:

- `run_sdk` wraps each run or resume in a root span, `sdk run`, that carries our `run_id`, so a trace leads back to the SQLite record. LangSmith's `claude.conversation` span nests under it.
- `instrument_agent_sdk(status)` patches the SDK **only when tracing is on**. Once patched, the integration posts each model turn whether or not tracing is enabled, so "off" has to mean "never patched". A test pins this.
- It must run before `build_options()`: the integration wraps tool handlers when they are created.
- LangSmith puts its hooks in front of ours. A test fires `PreToolUse` through the real client and checks our allowlist hook still denies and still writes its audit row.
- The stream is wrapped in `aclosing`, so a failure in the runner's loop disconnects the client in the task that connected it (an SDK requirement), not later from the garbage collector.

**(b) The Critic server is traced with two new packages.** Pydantic AI emits OpenTelemetry spans; LangSmith ingests them through `langsmith.integrations.otel`.

| Option | Effect |
|---|---|
| **Chosen: add `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`** | The Critic's model calls, retries, and output validation show up as their own trace. Our code only uses them when tracing is on; nothing is exported otherwise. |
| Rejected: no new dependencies | Only the Moderator-side span on `CriticClient.score` would exist: latency, retries, and the scorecard that came back, but nothing from inside the Critic process. |

How it is built:

- `critic_instrumentation(status)` returns Pydantic AI `InstrumentationSettings` on a `TracerProvider` that belongs to the Critic. It does not set the global provider or call `Agent.instrument_all()`, so an operator's existing OpenTelemetry setup is left alone.
- `create_app` instruments only the default agent. An agent passed in by a caller is left as it came.
- If the two packages are missing, the Critic logs a warning that names them and runs untraced.

## Consequences

- An operator can see where a Moderator run spent its time and tokens without reading SQLite.
- Tracing uploads full prompts, transcripts, and memos to a third party. The guide ([docs/tracing.md](../tracing.md)) says so before it says how to turn it on.
- The Moderator and the Critic are separate processes and produce **separate traces**. Nothing carries a trace id across the A2A call yet. Linking them needs W3C `traceparent` propagation in `CriticClient` and the Critic's middleware. That's on the stretch list.
- `wrap_anthropic` and `@traceable` are in the hot path. With tracing off they are pass-throughs; the suite proves the loop behaves the same either way.
- The SDK orchestrator now talks to the CLI through `ClaudeSDKClient` whether or not tracing is on. One prompt, one response, then disconnect: the same shape as `query()`. A side effect is a new test seam: a fake CLI transport runs the real client, with the real options and hooks, for free.
- Two more dependencies, and what they pull in (`protobuf`, `googleapis-common-protos`, and OpenTelemetry's proto and exporter-common packages).
- If LangSmith can't be reached, the Critic's spans are retried when the process exits. Measured locally against a dead port: the scoring run was unaffected, and exit took about 8 seconds longer.
- The SDK run and the Critic are separate traces too, for the same reason as the Moderator and the Critic.
- The tests check the spans we emit: a fake LangSmith client for the Moderator and the SDK, and a recorder in place of the network half of the span processor for the Critic. The first real upload was the M9 smoke run on 2026-12-10: all three paths arrived in LangSmith with the expected names and nesting, and the Critic's Pydantic AI spans arrived as `invoke_agent focusgroup-critic` with one `chat` child. How they look in the LangSmith UI was not reviewed by eye.
