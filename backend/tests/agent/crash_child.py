"""Child process for the kill -9 test: starts a run whose tool hangs, so the
parent can SIGKILL it mid-tool. Run as: python -m tests.agent.crash_child DB RUN_ID"""

import asyncio
import sys

from app.agent.loop import AgentRunner, Budget
from app.agent.store import EventStore
from app.agent.tools import ToolInput, ToolRegistry, ToolSpec
from tests.agent.fakes import FakeLLM, tool_use_response


class SaveInput(ToolInput):
    body: str


async def hang(args, ctx):
    await asyncio.sleep(60)
    return {"saved": True}


async def approve(name, args):
    return True


async def main(db: str, run_id: str) -> None:
    store = EventStore(db)
    reg = ToolRegistry(audit=store, confirm=approve)
    reg.register(ToolSpec("save", "Save a memo", SaveInput, hang, side_effect=True, timeout_s=120))
    llm = FakeLLM([tool_use_response([("tu_save", "save", {"body": "Recommend Option A"})])])
    runner = AgentRunner(
        llm=llm, registry=reg, store=store, system_prompt="test", allowlist={"save"}, budget=Budget()
    )
    await runner.run("Save a recommendation", run_id=run_id)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
