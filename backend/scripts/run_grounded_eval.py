"""PAID eval: run the hand-rolled Moderator N times and grade each answer for grounding.

    python scripts/run_grounded_eval.py --runs 3

Each run makes real model calls (Moderator + the LangGraph simulation, plus the
Critic if it's running). Side effects are auto-approved into a temp reports dir.
The composites a memo is graded against come from the run's own tool results,
so the grader checks the answer against what the agent actually saw.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.cli import build_runner  # noqa: E402
from app.agent.store import EventStore  # noqa: E402
from app.evals.grounded import grade_recommendation  # noqa: E402
from app.tracing import configure_tracing  # noqa: E402

GOAL = "Using the shipped example config, run one focus group with phase3_rounds=1 and recommend the strongest name."


def composites_seen(store: EventStore, run_id: str) -> dict[str, float]:
    """The last composites any tool reported in this run: the Critic's if it ran, else the simulation's."""
    found: dict[str, float] = {}
    for event in store.events(run_id):
        if event.kind != "tool_completed" or event.payload["is_error"]:
            continue
        body = event.payload["content"].split("\n", 1)[-1].rsplit("\n", 1)[0]
        try:
            data = json.loads(body)
        except ValueError:
            continue
        if isinstance(data, dict):
            found = data.get("composites") or data.get("preliminary_composites") or found
    return found


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    configure_tracing("moderator")
    with tempfile.TemporaryDirectory() as tmp:
        store = EventStore(Path(tmp) / "eval.db")
        scores = []
        for i in range(args.runs):
            runner = build_runner(store, reports_dir=str(Path(tmp) / "reports"), auto_yes=True)
            result = await runner.run(GOAL)
            composites = composites_seen(store, result.run_id)
            report = grade_recommendation(result.final_text or "", composites)
            scores.append(report.score)
            print(f"run {i + 1}: status={result.status} score={report.score:.2f} problems={report.problems}")
        store.close()
    mean = sum(scores) / len(scores)
    print(f"\nmean grounding score over {len(scores)} runs: {mean:.2f}")
    return 0 if mean == 1.0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
