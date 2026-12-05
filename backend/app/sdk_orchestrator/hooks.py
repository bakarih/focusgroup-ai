"""PreToolUse hook: per-agent allowlists and the audit log, enforced by the SDK
before any tool runs (ADR-0005). The tool registry checks again inside each
local tool; the hook is the outer gate that also covers built-in and remote
MCP tools the registry never sees.
"""

from typing import Any

from app.agent.tools import AuditSink, args_digest

PERSONA_PREFIX = "persona-"


class CallLedger:
    """Hands the SDK's tool_use_id from the hook to the tool handler.

    @tool handlers only receive their arguments, but idempotency keys need a
    stable per-call id. The hook sees the id, notes it under (tool, args), and
    the handler takes it. With no note (a direct call in a test), the id falls
    back to a digest of the arguments, which is stable too.
    """

    def __init__(self):
        self._pending: dict[tuple[str, str], list[str]] = {}

    def note(self, tool_name: str, tool_input: dict, tool_use_id: str) -> None:
        self._pending.setdefault((tool_name, args_digest(tool_input)), []).append(tool_use_id)

    def take(self, tool_name: str, tool_input: dict) -> str:
        key = (tool_name, args_digest(tool_input))
        ids = self._pending.get(key)
        if ids:
            return ids.pop(0)
        return f"sdk-{key[1][:16]}"


def _role(input_data: dict[str, Any]) -> str:
    agent_type = input_data.get("agent_type")
    if not agent_type:
        return "main"
    return "persona" if agent_type.startswith(PERSONA_PREFIX) else agent_type


def make_pre_tool_use_hook(
    allowlists: dict[str, set[str]],
    *,
    audit: AuditSink,
    run_id: str,
    ledger: CallLedger | None = None,
):
    async def pre_tool_use(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        tool_name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input") or {}
        role = _role(input_data)
        allowed = allowlists.get(role, set())  # an unknown role gets no tools at all
        digest = args_digest(tool_input)
        if tool_name in allowed:
            if ledger is not None and tool_use_id:
                ledger.note(tool_name, tool_input, tool_use_id)
            audit.audit(run_id, tool_name, "allowed", digest, 0, f"sdk hook, role={role}")
            return {}  # no opinion: the SDK's own permission rules (allowed_tools) apply
        reason = f"{tool_name} is not on the {role} agent's allowlist"
        audit.audit(run_id, tool_name, "denied", digest, 0, f"sdk hook: {reason}")
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    return pre_tool_use
