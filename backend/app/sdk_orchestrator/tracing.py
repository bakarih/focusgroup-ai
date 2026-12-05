"""LangSmith tracing for the Agent SDK orchestrator (ADR-0007).

app.tracing decides whether tracing is on. This module turns on the one
integration that is specific to the Agent SDK: LangSmith's own, which patches
ClaudeSDKClient and SdkMcpTool in place to record model turns, tool calls,
and subagents.

Call instrument_agent_sdk() before build_options(): tool handlers are wrapped
when they are created.

The SDK is only patched when tracing is on. Once patched, the integration
posts each model turn whether or not tracing is enabled, so "off" has to mean
"never patched".
"""

import logging

from app.tracing import TracingStatus

logger = logging.getLogger(__name__)


def instrument_agent_sdk(status: TracingStatus) -> bool:
    """Patch the Agent SDK for tracing, only when tracing is on. Never raises."""
    if not status.enabled:
        return False  # leave the SDK's classes exactly as they shipped
    try:
        from langsmith.integrations import claude_agent_sdk as integration

        if integration.configure_claude_agent_sdk():
            return True
        logger.warning("sdk: LangSmith could not instrument the Agent SDK; SDK turns will be untraced.")
    except Exception:
        logger.warning("sdk: tracing setup failed; SDK turns will be untraced.", exc_info=True)
    return False
