"""Command line for the hand-rolled Moderator.

    python -m app.agent.cli run "Pick the strongest name for the Spectrum Hire suite"
    python -m app.agent.cli resume <run_id>      # after a crash, Ctrl-C, or kill -9
    python -m app.agent.cli show <run_id>        # the event log and audit rows
    python -m app.agent.cli runs                 # recent runs

`run` and `resume` make real model calls (they need ANTHROPIC_API_KEY or an
`ant auth login` profile). `request_critique` needs the Critic running and
CRITIC_A2A_TOKEN set; without it the tool reports the Critic as unavailable.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable

from app.agent.context import ContextPolicy
from app.agent.llm import AnthropicLLM
from app.agent.loop import AgentRunner, Budget
from app.agent.moderator_tools import ALLOWLISTS, MODERATOR_SYSTEM_PROMPT, build_moderator_registry
from app.agent.store import EventStore
from app.config import settings
from app.tracing import configure_tracing


def make_llm():
    return AnthropicLLM(
        model=settings.agent_model,
        effort=settings.agent_effort,
        max_tokens=settings.agent_max_tokens,
        use_fallbacks=settings.agent_use_fallbacks,
        api_key=settings.anthropic_api_key or None,  # backend/.env isn't exported to os.environ
    )


def make_critic():
    if not settings.critic_a2a_token:
        return None
    from app.critic.client import CriticClient

    return CriticClient(settings.critic_a2a_url, settings.critic_a2a_token, timeout_s=settings.critic_timeout_s)


def make_confirm(*, auto_yes: bool, ask: Callable[[str], str] = input):
    async def confirm(name: str, args: dict) -> bool:
        if auto_yes:
            return True
        preview = json.dumps(args, indent=2)[:1500]
        answer = await asyncio.to_thread(ask, f"\nThe agent wants to run {name} with:\n{preview}\nAllow? [y/N] ")
        return answer.strip().lower() in ("y", "yes")

    return confirm


def build_runner(store: EventStore, *, reports_dir: str, auto_yes: bool, role: str = "moderator") -> AgentRunner:
    registry = build_moderator_registry(
        reports_dir=reports_dir, critic=make_critic(), confirm=make_confirm(auto_yes=auto_yes), audit=store
    )
    return AgentRunner(
        llm=make_llm(),
        registry=registry,
        store=store,
        system_prompt=MODERATOR_SYSTEM_PROMPT,
        allowlist=ALLOWLISTS[role],
        budget=Budget(),
        context_policy=ContextPolicy(max_context_tokens=settings.agent_max_context_tokens),
        agent_name=role,
    )


def _print_result(result) -> None:
    print(f"run_id: {result.run_id}")
    print(f"status: {result.status}" + (f" ({result.reason})" if result.reason else ""))
    print(f"iterations: {result.iterations}  tool calls: {result.tool_calls}  "
          f"tokens: {result.usage}  peak context: {result.peak_context_tokens}")
    if result.final_text:
        print("\n" + result.final_text)


def _show(store: EventStore, run_id: str) -> int:
    run = store.get_run(run_id)
    if run is None:
        print(f"no run {run_id!r}", file=sys.stderr)
        return 1
    print(f"{run['run_id']}  [{run['status']}]  {run['goal']}")
    for event in store.events(run_id):
        p = event.payload
        if event.kind == "llm_response":
            detail = f"stop={p['stop_reason']} tools={[b['name'] for b in p['content'] if b.get('type') == 'tool_use']}"
        elif event.kind == "tool_started":
            detail = f"{p['name']} ({p['tool_use_id']})"
        elif event.kind == "tool_completed":
            detail = f"{p['tool_use_id']} decision={p.get('decision')} error={p['is_error']} flagged={p.get('flagged')}"
        else:
            detail = json.dumps({k: v for k, v in p.items() if k != "summary"}, default=str)[:160]
        print(f"  {event.seq:>3} {event.kind:<18} {detail}")
    rows = store.audit_rows(run_id)
    if rows:
        print("audit:")
        for r in rows:
            print(f"  {r['tool']:<22} {r['decision']:<9} {r['duration_ms']:>6}ms  {r['detail'][:80]}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.agent.cli", description="FocusGroup.AI Moderator agent")
    parser.add_argument("--db", default=settings.agent_db_path)
    parser.add_argument("--reports", default=settings.reports_dir)
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="start a run")
    run_p.add_argument("goal")
    run_p.add_argument("--run-id")
    run_p.add_argument("--yes", action="store_true", help="approve side effects without asking")
    run_p.add_argument("--role", default="moderator", choices=sorted(ALLOWLISTS))
    resume_p = sub.add_parser("resume", help="resume a run from its event log")
    resume_p.add_argument("run_id")
    resume_p.add_argument("--yes", action="store_true")
    show_p = sub.add_parser("show", help="print a run's event log and audit rows")
    show_p.add_argument("run_id")
    sub.add_parser("runs", help="list recent runs")
    args = parser.parse_args(argv)

    store = EventStore(args.db)
    try:
        if args.command == "show":
            return _show(store, args.run_id)
        if args.command == "runs":
            for r in store.list_runs():
                print(f"{r['run_id']}  [{r['status']:<9}] {r['agent']:<9} {r['goal'][:70]}")
            return 0
        configure_tracing("moderator")  # run and resume make model calls; show and runs don't
        if args.command == "run":
            runner = build_runner(store, reports_dir=args.reports, auto_yes=args.yes, role=args.role)
            result = asyncio.run(runner.run(args.goal, run_id=args.run_id))
        else:
            run = store.get_run(args.run_id)
            if run is None:
                print(f"no run {args.run_id!r}", file=sys.stderr)
                return 1
            if run["agent"] not in ALLOWLISTS:
                print(f"{args.run_id!r} is a {run['agent']!r} run; resume it with scripts/smoke_sdk.py", file=sys.stderr)
                return 1
            runner = build_runner(store, reports_dir=args.reports, auto_yes=args.yes, role=run["agent"])
            result = asyncio.run(runner.resume(args.run_id))
        _print_result(result)
        return 0 if result.status == "completed" else 1
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
