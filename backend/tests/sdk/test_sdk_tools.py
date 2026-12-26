import json

import pytest

from app.agent.store import EventStore
from app.critic.scorecard import CritiqueRequest, Scorecard
from app.sdk_orchestrator.hooks import CallLedger
from app.sdk_orchestrator.tools import build_local_tools
from tests.critic.helpers import scorecard_args

PANEL = {
    "company_context": "Test Co",
    "framework_description": "names",
    "candidates": ["Option A", "Option B"],
    "personas": [
        {"id": "cfo", "name": "The CFO", "description": "cost", "weight": 60},
        {"id": "eng", "name": "The Engineer", "description": "craft", "weight": 40},
    ],
}


class FakeCritic:
    def __init__(self):
        self.requests = []

    async def score(self, request: CritiqueRequest) -> Scorecard:
        self.requests.append(request)
        args = scorecard_args(request.candidates, request.persona_ids, category_ids=request.category_ids)
        return Scorecard.model_validate(args)


async def approve(name, args):
    return True


@pytest.fixture
def store(tmp_path):
    s = EventStore(tmp_path / "a.db")
    yield s
    s.close()


def tools_by_name(store, run_id, tmp_path, critic=None):
    tools = build_local_tools(
        store=store, run_id=run_id, ledger=CallLedger(), critic=critic,
        reports_dir=tmp_path / "reports", confirm=approve,
    )
    return {t.name: t for t in tools}


def _text(result):
    return result["content"][0]["text"]


async def test_tools_go_through_the_same_registry_pipeline(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    ok = await tools["compute_composite"].handler(
        {"ratings": [{"persona_id": "a", "rating": 8, "weight": 60}, {"persona_id": "b", "rating": 5, "weight": 40}]}
    )
    assert '"composite": 6.8' in _text(ok)
    assert 'trust="untrusted"' in _text(ok)
    bad = await tools["compute_composite"].handler({"ratings": "nope"})
    assert bad.get("is_error") is True
    assert [r["decision"] for r in store.audit_rows(run_id)] == ["allowed", "invalid"]


async def test_a_panel_run_by_subagents_can_be_critiqued_over_a2a(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    critic = FakeCritic()
    tools = tools_by_name(store, run_id, tmp_path, critic=critic)

    started = json.loads(_text(await tools["start_panel"].handler(PANEL)).split("\n", 1)[1].rsplit("\n", 1)[0])
    sim_id = started["simulation_id"]
    for persona in ("cfo", "eng"):
        await tools["record_turn"].handler(
            {"simulation_id": sim_id, "persona_id": persona, "phase_index": 2, "candidate_name": None,
             "content": f"{persona} prefers Option A."}
        )
    result = await tools["request_critique"].handler({"simulation_id": sim_id})
    assert '"ranking"' in _text(result)
    assert [t["persona_name"] for t in critic.requests[0].transcript] == ["The CFO", "The Engineer"]


async def test_record_turn_rejects_unknown_personas(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    started = _text(await tools["start_panel"].handler(PANEL))
    sim_id = started.split('"simulation_id": "')[1].split('"')[0]
    result = await tools["record_turn"].handler(
        {"simulation_id": sim_id, "persona_id": "ghost", "phase_index": 0, "candidate_name": "Option A", "content": "hi"}
    )
    assert result.get("is_error") is True
    assert "ghost" in _text(result)


def _panel_id(result):
    return _text(result).split('"simulation_id": "')[1].split('"')[0]


async def test_start_panel_rejects_an_invalid_panel(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    result = await tools["start_panel"].handler({**PANEL, "candidates": ["Only One"]})
    assert result.get("is_error") is True
    assert "start_panel failed: invalid panel: " in _text(result)
    assert "at least 2 items" in _text(result)


async def test_starting_the_same_panel_again_keeps_its_turns(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    sim_id = _panel_id(await tools["start_panel"].handler(PANEL))
    turn = {"simulation_id": sim_id, "persona_id": "cfo", "phase_index": 0, "candidate_name": "Option A",
            "content": "first"}
    await tools["record_turn"].handler(turn)

    assert _panel_id(await tools["start_panel"].handler(PANEL)) == sim_id
    turns = store.get_artifact(run_id, f"simulation:{sim_id}")["turns"]
    assert [t["content"] for t in turns] == ["first"]


@pytest.mark.parametrize(
    "change, message",
    [
        ({"simulation_id": "panel-nope"}, "no panel 'panel-nope'; call start_panel first"),
        ({"candidate_name": "Option Z"}, "'Option Z' is not one of the candidates ['Option A', 'Option B']"),
    ],
)
async def test_record_turn_rejects_an_unknown_panel_or_candidate(store, tmp_path, change, message):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    sim_id = _panel_id(await tools["start_panel"].handler(PANEL))
    turn = {"simulation_id": sim_id, "persona_id": "cfo", "phase_index": 0, "candidate_name": "Option A",
            "content": "hi"}
    result = await tools["record_turn"].handler({**turn, **change})
    assert result.get("is_error") is True
    assert message in _text(result)
    assert store.get_artifact(run_id, f"simulation:{sim_id}")["turns"] == []


OWN_CATEGORIES = [{"id": "cost", "label": "Cost", "description": "10 means cheap."}]
DEFAULT_IDS = ["scope_coverage", "corporate_safety", "modern_edge", "storytelling_value"]


@pytest.mark.parametrize(
    ("extra", "ids"),
    [({"scoring_categories": []}, DEFAULT_IDS), ({"scoring_categories": OWN_CATEGORIES}, ["cost"])],
    ids=["empty list", "own set"],
)
async def test_a_panel_is_critiqued_on_the_categories_it_was_opened_with(store, tmp_path, extra, ids):
    run_id = store.create_run("g", agent="sdk")
    critic = FakeCritic()
    tools = tools_by_name(store, run_id, tmp_path, critic=critic)
    sim_id = _panel_id(await tools["start_panel"].handler({**PANEL, **extra}))

    result = await tools["request_critique"].handler({"simulation_id": sim_id})

    assert not result.get("is_error"), _text(result)
    assert critic.requests[0].category_ids == ids


async def test_start_panel_names_what_is_wrong_with_the_categories(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    tools = tools_by_name(store, run_id, tmp_path)
    bad = {**PANEL, "scoring_categories": OWN_CATEGORIES * 2}
    result = await tools["start_panel"].handler(bad)
    assert result.get("is_error") is True
    assert "start_panel failed: invalid panel: scoring_categories: " in _text(result)
    assert "used more than once: 'cost'" in _text(result)


def test_start_panel_asks_for_categories_in_its_schema(store, tmp_path):
    run_id = store.create_run("g", agent="sdk")
    schema = tools_by_name(store, run_id, tmp_path)["start_panel"].input_schema
    assert "scoring_categories" in schema["required"]
    assert "brand or product name" in schema["properties"]["scoring_categories"]["description"]
