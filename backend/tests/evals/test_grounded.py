import json
from pathlib import Path

import pytest

from app.evals.grounded import grade_recommendation

CASES = json.loads((Path(__file__).resolve().parents[2] / "evals" / "grounded_cases.json").read_text())

COMPOSITES = {"Option A": 7.4, "Option B": 6.1}


def test_a_grounded_memo_passes_every_check():
    report = grade_recommendation("Recommendation: Option A\n\nOption A scored 7.4 against 6.1 for Option B.", COMPOSITES)
    assert report.score == 1.0
    assert report.problems == []


def test_recommending_the_lower_scored_option_fails():
    report = grade_recommendation("Recommendation: Option B\n\nB had 6.1.", COMPOSITES)
    assert report.checks["recommends_top_ranked"] is False


def test_a_made_up_number_fails():
    report = grade_recommendation("Recommendation: Option A\n\nOption A scored 8.9.", COMPOSITES)
    assert report.checks["numbers_grounded"] is False
    assert any("8.9" in p for p in report.problems)


def test_an_unknown_candidate_fails():
    report = grade_recommendation("Recommendation: Option Z\n\nZ is great.", COMPOSITES)
    assert report.checks["names_a_real_candidate"] is False


def test_a_memo_without_a_recommendation_line_fails():
    report = grade_recommendation("Option A seems best at 7.4.", COMPOSITES)
    assert report.checks["has_recommendation_line"] is False


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_the_grader_agrees_with_every_labeled_case(case):
    report = grade_recommendation(case["memo"], case["composites"])
    assert (report.score == 1.0) is case["grounded"], report.problems
