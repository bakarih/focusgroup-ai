"""Context management: the context window is a budget (ADR-0004).

Everything here keeps the history append-only. Tool results are truncated
before they enter the history (tools.py), and compaction replaces the whole
history with one summary turn rather than editing earlier turns, so no
thinking block is ever replayed after an edit to the prefix it was bound to.
"""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

SUMMARY_RESULT_CHARS = 240


def estimate_tokens(obj: Any) -> int:
    """~4 characters per token. Offline and free; calibrate with AnthropicLLM.count_tokens."""
    text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    return math.ceil(len(text) / 4)


def request_tokens(system: str, tools: list[dict], messages: list[dict]) -> int:
    return estimate_tokens(system) + estimate_tokens(tools) + estimate_tokens(messages)


@dataclass
class ContextPolicy:
    max_context_tokens: int = 60_000


Summarizer = Callable[[str, list[dict]], str]


def _blocks(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return list(content or [])


def deterministic_summary(goal: str, messages: list[dict]) -> str:
    """A free, testable summary: earlier summaries, the model's notes, and each tool call
    with the start of its result. Enough to finish the job; the artifacts keep the detail."""
    lines: list[str] = []
    calls: dict[str, str] = {}
    for message in messages:
        for block in _blocks(message.get("content")):
            kind = block.get("type")
            if kind == "text":
                text = block.get("text", "")
                if "<progress_summary>" in text:
                    inner = text.split("<progress_summary>", 1)[1].split("</progress_summary>", 1)[0]
                    lines.extend(line for line in inner.strip().splitlines() if line.strip())
                elif message["role"] == "assistant" and text.strip():
                    lines.append(f"- note: {text.strip()[:SUMMARY_RESULT_CHARS]}")
            elif kind == "tool_use":
                args = json.dumps(block.get("input", {}), default=str)[:120]
                calls[block["id"]] = f"{block['name']}({args})"
            elif kind == "tool_result":
                call = calls.get(block.get("tool_use_id", ""), "tool")
                content = block.get("content", "")
                if not isinstance(content, str):
                    content = json.dumps(content, default=str)
                status = "error" if block.get("is_error") else "ok"
                lines.append(f"- called {call} -> {status}: {content[:SUMMARY_RESULT_CHARS]}")
    return "\n".join(lines) if lines else "- nothing done yet"


def compacted_messages(goal: str, summary: str) -> list[dict]:
    """A fresh history: one user turn holding the goal and the progress so far."""
    return [
        {
            "role": "user",
            "content": (
                f"{goal}\n\n"
                "Earlier work on this task was compacted to save context. Progress so far:\n"
                f"<progress_summary>\n{summary}\n</progress_summary>\n"
                "Continue from here. Re-use the ids above instead of redoing work."
            ),
        }
    ]


def budget_transcript(turns: list[dict], max_tokens: int, verdict_phase: int = 2) -> list[dict]:
    """Fit a focus-group transcript into a token budget for the Critic.

    Verdict-phase turns are always kept: they're where personas commit. Earlier
    turns are added back newest first while they fit. Order is preserved.
    """
    verdicts = [t for t in turns if t.get("phase_index") == verdict_phase]
    earlier = [t for t in turns if t.get("phase_index") != verdict_phase]
    kept = list(verdicts)
    for turn in reversed(earlier):
        if estimate_tokens(kept + [turn]) > max_tokens:
            break
        kept.append(turn)
    position = {id(t): i for i, t in enumerate(turns)}
    return sorted(kept, key=lambda t: position[id(t)])
