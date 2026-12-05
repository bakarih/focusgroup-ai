"""PAID smoke run: the Claude Agent SDK orchestrator end to end.

Needs: ANTHROPIC_API_KEY (or an `ant auth login` profile), the main app running
on :8000 (for /mcp), and, for scoring, the Critic on :8001 with CRITIC_A2A_TOKEN.

    python scripts/smoke_sdk.py "Pick the strongest name for the Spectrum Hire suite"
    python scripts/smoke_sdk.py --resume <run_id>      # after killing the first one
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.cli import make_confirm, make_critic  # noqa: E402
from app.agent.store import EventStore  # noqa: E402
from app.config import settings  # noqa: E402
from app.examples import load_hiring_tool_example  # noqa: E402
from app.sdk_orchestrator.options import build_options  # noqa: E402
from app.sdk_orchestrator.runner import run_sdk  # noqa: E402
from app.sdk_orchestrator.tracing import instrument_agent_sdk  # noqa: E402
from app.tracing import configure_tracing  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("goal", nargs="?")
    parser.add_argument("--resume", dest="run_id")
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    if not args.goal and not args.run_id:
        parser.error("give a goal, or --resume RUN_ID")

    # Tracing (ADR-0007): off unless LANGSMITH_TRACING=true. Before build_options, so tool handlers are wrapped.
    instrument_agent_sdk(configure_tracing("sdk"))
    store = EventStore(settings.agent_db_path)
    personas = load_hiring_tool_example()["personas"]
    critic = make_critic()

    def options_factory(*, run_id, resume):
        return build_options(
            store=store, run_id=run_id, personas=personas, resume=resume,
            critic=critic, confirm=make_confirm(auto_yes=args.yes),
        )

    result = await run_sdk(args.goal, store=store, run_id=args.run_id, options_factory=options_factory)
    print(f"run_id: {result.run_id}  status: {result.status}  session: {result.session_id}  cost: {result.cost_usd}")
    if result.final_text:
        print("\n" + result.final_text)
    store.close()
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
