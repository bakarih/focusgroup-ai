import json
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent


def load_hiring_tool_example() -> dict:
    return json.loads((EXAMPLES_DIR / "hiring_tool_config.json").read_text(encoding="utf-8"))


def load_decision_rehearsal_example() -> dict:
    return json.loads((EXAMPLES_DIR / "decision_rehearsal_config.json").read_text(encoding="utf-8"))
