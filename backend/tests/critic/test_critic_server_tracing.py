"""Tracing inside the Critic process (ADR-0007, decision b): Pydantic AI's
OpenTelemetry spans, sent through LangSmith's span processor. The processor's
network half is swapped for a recorder here, so nothing leaves the process."""

import logging
import sys
from pathlib import Path

from opentelemetry.trace import StatusCode

from app.critic import server
from app.critic.agent import build_critic_agent
from app.critic.tracing import critic_instrumentation
from app.tracing import TracingStatus
from tests.critic.helpers import correct_model, running_critic, wrong_then_right_model
from tests.critic.test_a2a_roundtrip import TOKEN, _client, _request

BACKEND = Path(__file__).resolve().parents[2]
ON = TracingStatus(True, "test-project", "on")
OFF = TracingStatus(False, None, "LANGSMITH_TRACING is not set to true")
KEY = "lsv2_not_a_real_key"
ENV = {"LANGSMITH_API_KEY": KEY}


class Recorder:
    """Stands where BatchSpanProcessor would: keeps the spans and the exporter, sends nothing."""

    instances: list["Recorder"] = []

    def __init__(self, exporter):
        self.exporter = exporter
        self.spans = []
        Recorder.instances.append(self)

    def on_start(self, span, parent_context=None):
        pass

    def on_end(self, span):
        self.spans.append(span)

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True


def recorded(settings_on):
    """The spans that reached LangSmith's processor, and where they were headed."""
    recorder = Recorder.instances[-1]
    return recorder.spans, recorder.exporter


def attributes_of(spans) -> str:
    return repr([dict(span.attributes) for span in spans])


def children_of(spans, parent):
    return [s for s in spans if s.parent is not None and s.parent.span_id == parent.context.span_id]


def successful_run(spans):
    # fasta2a tries a streamed run first; the test model can't stream, so the first
    # task leaves one errored run behind. A real model streams and leaves one run.
    return next(s for s in spans if s.name.startswith("invoke_agent") and s.status.status_code is not StatusCode.ERROR)


# --- turning it on ------------------------------------------------------------


def test_no_instrumentation_when_tracing_is_off():
    assert critic_instrumentation(OFF, environ=ENV) is None


def test_the_default_critic_is_not_instrumented_when_tracing_is_off(monkeypatch):
    built = {}

    def capture(**kwargs):
        built.update(kwargs)
        return build_critic_agent(model=correct_model(), **kwargs)

    monkeypatch.setattr(server, "build_critic_agent", capture)
    server.create_app(token=TOKEN, url="http://critic")
    assert built == {"instrument": None}


def test_the_default_critic_is_instrumented_when_tracing_is_on(monkeypatch):
    sentinel = object()
    built = {}
    monkeypatch.setattr(server, "configure_tracing", lambda component: ON)
    monkeypatch.setattr(server, "critic_instrumentation", lambda status: sentinel if status is ON else None)
    monkeypatch.setattr(server, "build_critic_agent", lambda **kwargs: built.update(kwargs) or build_critic_agent(model=correct_model()))
    server.create_app(token=TOKEN, url="http://critic")
    assert built == {"instrument": sentinel}


def test_missing_opentelemetry_packages_leave_the_critic_untraced(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "opentelemetry.sdk.trace", None)  # as if opentelemetry-sdk weren't installed
    with caplog.at_level(logging.WARNING):
        assert critic_instrumentation(ON, environ=ENV) is None
    assert "opentelemetry-sdk" in caplog.text and "opentelemetry-exporter-otlp-proto-http" in caplog.text
    assert "untraced" in caplog.text


def test_the_opentelemetry_packages_are_in_requirements():
    requirements = (BACKEND / "requirements.txt").read_text()
    assert "opentelemetry-sdk" in requirements
    assert "opentelemetry-exporter-otlp-proto-http" in requirements


# --- what a trace looks like ----------------------------------------------------


async def test_a_critic_run_reaches_langsmiths_processor_bound_for_the_operators_project(caplog):
    with caplog.at_level(logging.DEBUG):
        settings_on = critic_instrumentation(ON, environ=ENV, span_processor=Recorder)
    agent = build_critic_agent(model=correct_model(), instrument=settings_on)
    await agent.run(_request().to_prompt())

    spans, exporter = recorded(settings_on)
    run = successful_run(spans)
    assert run.name == "invoke_agent focusgroup-critic"
    assert run.parent is None  # its own trace: nothing links it to the Moderator's yet
    assert [s.name.split()[0] for s in children_of(spans, run)] == ["chat"]
    assert run.resource.attributes["service.name"] == "focusgroup-critic"
    assert run.attributes["langsmith.metadata.agent"] == "critic"

    assert exporter.project == "test-project"
    assert exporter._endpoint.endswith("/otel/v1/traces")
    assert KEY not in caplog.text  # the key is used, never logged
    assert KEY not in attributes_of(spans)


async def test_over_a2a_the_trace_shows_the_retry_and_never_the_bearer_token():
    settings_on = critic_instrumentation(ON, environ=ENV, span_processor=Recorder)
    calls = []
    app = server.create_app(
        agent=build_critic_agent(model=wrong_then_right_model(calls), instrument=settings_on),
        token=TOKEN, url="http://critic",
    )
    async with running_critic(app) as http:
        scorecard = await _client(http).score(_request())
    assert len(scorecard.candidates) == 2

    spans, _ = recorded(settings_on)
    run = successful_run(spans)
    model_calls = [s for s in children_of(spans, run) if s.name.startswith("chat")]
    assert len(model_calls) == 2  # the wrong answer, then the retry the output validator forced
    everything = attributes_of(spans)
    assert "A wins." in everything  # the transcript is in the trace: say so in the guide
    assert TOKEN not in everything
    assert KEY not in everything


async def test_a_supplied_agent_is_left_alone(monkeypatch):
    monkeypatch.setattr(server, "configure_tracing", lambda component: ON)
    agent = build_critic_agent(model=correct_model())
    server.create_app(agent=agent, token=TOKEN, url="http://critic")
    assert agent.instrument is None
