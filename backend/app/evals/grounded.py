"""Grounded-answer eval: is the Moderator's recommendation supported by the scores?

Four deterministic checks, each a way an agent's answer drifts from its tools:
  has_recommendation_line  the memo starts with "Recommendation: <name>"
  names_a_real_candidate   that name is one of the scored candidates
  recommends_top_ranked    it's the highest composite
  numbers_grounded         every decimal score cited matches a composite (to 0.01)

The grader is deterministic so it runs in the free test suite against labeled
memos (evals/grounded_cases.json), and in scripts/run_grounded_eval.py against
live runs.
"""

import re
from dataclasses import dataclass, field

RECOMMENDATION = re.compile(r"^\s*Recommendation:\s*(?P<name>.+?)\s*$", re.MULTILINE)
# A score like 7.4 or 7.85; a sentence-ending period after it ("scored 8.9.") still counts.
DECIMAL = re.compile(r"(?<![\d.])(\d{1,2}\.\d{1,2})(?!\d)(?!\.\d)")


@dataclass
class GroundingReport:
    score: float
    checks: dict[str, bool]
    problems: list[str] = field(default_factory=list)


def grade_recommendation(memo: str, composites: dict[str, float]) -> GroundingReport:
    problems: list[str] = []
    checks: dict[str, bool] = {}

    match = RECOMMENDATION.search(memo.strip().splitlines()[0] if memo.strip() else "")
    checks["has_recommendation_line"] = match is not None
    name = match.group("name").strip().rstrip(".") if match else None
    if not match:
        problems.append('the memo does not start with "Recommendation: <candidate>"')

    known = {c.lower(): c for c in composites}
    checks["names_a_real_candidate"] = bool(name and name.lower() in known)
    if name and not checks["names_a_real_candidate"]:
        problems.append(f"recommends {name!r}, which was never scored")

    top = max(composites, key=composites.__getitem__) if composites else None
    checks["recommends_top_ranked"] = bool(name and top and name.lower() == top.lower())
    if name and top and checks["names_a_real_candidate"] and not checks["recommends_top_ranked"]:
        problems.append(f"recommends {name!r} but {top!r} has the highest composite ({composites[top]})")

    cited = [float(n) for n in DECIMAL.findall(memo)]
    ungrounded = [n for n in cited if not any(abs(n - v) < 0.01 for v in composites.values())]
    checks["numbers_grounded"] = not ungrounded
    problems.extend(f"cites {n:g}, which matches no composite score" for n in ungrounded)

    score = sum(checks.values()) / len(checks)
    return GroundingReport(score=score, checks=checks, problems=problems)
