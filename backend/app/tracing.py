"""Opt-in LangSmith tracing (ADR-0007).

Call configure_tracing() once at the start of every process. It copies the
tracing settings from Settings into os.environ, because pydantic-settings
reads backend/.env but never exports it, and os.environ is the only place
LangSmith and LangChain look.

Tracing is a viewer. The SQLite event log is still the record of a run.
"""

import logging
import os
from collections.abc import MutableMapping
from dataclasses import dataclass

from app.config import Settings
from app.config import settings as default_settings

logger = logging.getLogger(__name__)

PLACEHOLDER_KEY = "your-langsmith-api-key-here"  # the value shipped in .env.example


@dataclass(frozen=True)
class TracingStatus:
    enabled: bool
    project: str | None
    reason: str


def _off(environ: MutableMapping[str, str], reason: str) -> TracingStatus:
    # Force the flags off rather than leaving them unset: a stale "true" in the
    # environment with no usable key would make every run log upload errors.
    environ["LANGSMITH_TRACING"] = "false"
    environ["LANGCHAIN_TRACING_V2"] = "false"
    return TracingStatus(False, None, reason)


def configure_tracing(
    component: str,
    *,
    settings: Settings | None = None,
    environ: MutableMapping[str, str] | None = None,
) -> TracingStatus:
    """Turn tracing on or off for this process, from Settings. Never raises.

    component names the process ("api", "moderator", "critic", "sdk") for the log line.
    """
    settings = settings or default_settings
    environ = os.environ if environ is None else environ

    if not settings.langsmith_tracing:
        return _off(environ, "LANGSMITH_TRACING is not set to true")

    key = settings.langsmith_api_key.strip()
    if not key or key == PLACEHOLDER_KEY:
        status = _off(environ, "LANGSMITH_TRACING is true but LANGSMITH_API_KEY is missing or still the placeholder")
        logger.warning("%s: tracing is off: %s.", component, status.reason)
        return status

    project = settings.langsmith_project
    # Both sets of names: LangSmith reads LANGSMITH_*, older LangChain releases read LANGCHAIN_*.
    for prefix, flag in (("LANGSMITH", "TRACING"), ("LANGCHAIN", "TRACING_V2")):
        environ[f"{prefix}_{flag}"] = "true"
        environ[f"{prefix}_API_KEY"] = key
        environ[f"{prefix}_PROJECT"] = project
    logger.info("%s: LangSmith tracing is on, project %r.", component, project)
    return TracingStatus(True, project, "on")


def main() -> int:
    """`python -m app.tracing`: say whether tracing would be on for this checkout. Sends nothing."""
    status = configure_tracing("check")
    if status.enabled:
        print(f"tracing: on, project {status.project!r}")
    else:
        print(f"tracing: off ({status.reason})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
