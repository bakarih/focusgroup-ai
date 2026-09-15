import json
from pathlib import Path

EXAMPLES_DIR = Path(__file__).resolve().parent


def load_hiring_tool_example() -> dict:
    return json.loads((EXAMPLES_DIR / "hiring_tool_config.json").read_text())
