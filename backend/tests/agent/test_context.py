from app.agent.context import (
    budget_transcript,
    compacted_messages,
    deterministic_summary,
    estimate_tokens,
    request_tokens,
)


def test_estimate_tokens_is_chars_over_four_rounded_up():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2


def test_estimate_tokens_handles_structures():
    assert estimate_tokens({"a": "b"}) == estimate_tokens('{"a": "b"}')


def test_request_tokens_counts_system_tools_and_messages():
    base = request_tokens("sys", [], [{"role": "user", "content": "hi"}])
    bigger = request_tokens("sys", [{"name": "t", "description": "x" * 400}], [{"role": "user", "content": "hi"}])
    assert bigger > base + 90


def test_deterministic_summary_lists_tool_calls_and_results():
    messages = [
        {"role": "user", "content": "Pick a name"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Running the focus group."},
                {"type": "tool_use", "id": "t1", "name": "run_focus_group", "input": {"candidates": ["A", "B"]}},
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "simulation_id sim-1; A=7.2 B=6.1"}],
        },
    ]
    summary = deterministic_summary("Pick a name", messages)
    assert "run_focus_group" in summary
    assert "sim-1" in summary
    assert "Running the focus group." in summary


def test_deterministic_summary_keeps_each_result_short():
    messages = [
        {"role": "user", "content": "g"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "y" * 5000}]},
    ]
    assert len(deterministic_summary("g", messages)) < 1000


def test_compacted_messages_is_a_single_user_turn_with_goal_and_summary():
    msgs = compacted_messages("Pick a name", "- ran sim-1")
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert "Pick a name" in msgs[0]["content"]
    assert "- ran sim-1" in msgs[0]["content"]


def _turn(i, phase, persona, content):
    return {"turn_index": i, "phase_index": phase, "persona_id": persona, "persona_name": persona, "content": content}


def test_budget_transcript_returns_everything_when_it_fits():
    turns = [_turn(i, 0, "p1", "short") for i in range(3)]
    assert budget_transcript(turns, max_tokens=10_000) == turns


def test_budget_transcript_keeps_verdicts_and_drops_oldest_early_turns_first():
    early = [_turn(i, 0, "p1", "e" * 400) for i in range(10)]
    verdicts = [_turn(10 + i, 2, "p1", "v" * 400) for i in range(2)]
    kept = budget_transcript(early + verdicts, max_tokens=600)
    kept_ids = [t["turn_index"] for t in kept]
    assert 10 in kept_ids and 11 in kept_ids
    assert 0 not in kept_ids
    assert kept_ids == sorted(kept_ids)
    assert estimate_tokens(kept) <= 600


def test_budget_transcript_always_keeps_verdicts_even_over_budget():
    verdicts = [_turn(i, 2, "p1", "v" * 4000) for i in range(2)]
    assert len(budget_transcript(verdicts, max_tokens=10)) == 2


def test_deterministic_summary_leaves_out_thinking_blocks():
    messages = [{
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": "private", "signature": "s"}, {"type": "text", "text": "Done."}],
    }]
    assert deterministic_summary("g", messages) == "- note: Done."


def test_deterministic_summary_writes_block_results_as_json():
    messages = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "A=7.2"}]},
        ]},
    ]
    assert deterministic_summary("g", messages) == '- called x({}) -> ok: [{"type": "text", "text": "A=7.2"}]'
