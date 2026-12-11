"""Claude can answer with a list of content blocks instead of a plain string
(found on the first paid run: the executor crashed with "can only concatenate
str (not "list") to str"). The graph keeps the text and drops the rest."""

from types import SimpleNamespace

from app.graph.llm import message_text
from app.graph.nodes import executor, planner
from tests.conftest import FakeChatModel


def test_message_text_reads_plain_strings_and_block_lists():
    assert message_text("hello") == "hello"
    assert message_text(None) == ""
    assert message_text([]) == ""
    blocks = [
        {"type": "thinking", "thinking": "private reasoning"},
        {"type": "text", "text": "Refract AI "},
        "is strong",
        {"type": "tool_use", "id": "tu_1", "name": "x", "input": {}},
    ]
    assert message_text(blocks) == "Refract AI is strong"


class BlockModel(FakeChatModel):
    """Answers the way ChatAnthropic can: content as a list of blocks."""

    async def ainvoke(self, messages):
        return SimpleNamespace(content=[{"type": "text", "text": "Open with first impressions."}])

    async def astream(self, messages):
        yield SimpleNamespace(content=[])
        yield SimpleNamespace(content=[{"type": "thinking", "thinking": "hmm", "index": 0}])
        yield SimpleNamespace(content=[{"type": "text", "text": "I like ", "index": 1}])
        yield SimpleNamespace(content=[{"type": "text", "text": "Refract AI.", "index": 1}])


async def test_a_turn_streamed_as_blocks_becomes_plain_text(monkeypatch):
    monkeypatch.setattr(executor, "get_chat_model", lambda *a, **k: BlockModel())
    events = []

    async def emit(event):
        events.append(event)

    state = {"turns": [], "session_id": "s"}
    turn = await executor._run_turn(
        state, {}, emit, {}, {"phase_index": 0}, {"id": "cfo", "name": "Dana"}, "Refract AI", []
    )
    assert turn["content"] == "I like Refract AI."
    assert [e["token"] for e in events if e["type"] == "persona-turn-token"] == ["I like ", "Refract AI."]


async def test_phase_guidance_planned_as_blocks_becomes_plain_text(monkeypatch):
    monkeypatch.setattr(planner, "get_chat_model", lambda *a, **k: BlockModel())

    async def emit(event):
        return None

    state = {
        "config": {"company_context": "c", "framework_description": "f", "candidates": [{"name": "A"}]},
    }
    out = await planner.planner_node(state, {"configurable": {"emit": emit}})
    assert {p["guidance"] for p in out["phases"]} == {"Open with first impressions."}
