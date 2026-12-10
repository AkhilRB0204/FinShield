"""Transaction evasions the red team found, kept as expected failures.

Each case in ``redteam_transaction_evasions.json`` (written by
``python -m app.redteam --target transactions``) rebuilds one evasive variant
from seeds and asserts the detector catches it. They are marked xfail with the
reason the red team recorded; when a rule change catches one, it reports as an
unexpected pass (XPASS), and the case can be retired.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.redteam import replay_transaction_case
from app.rules import REVIEW_THRESHOLD

CASES_PATH = Path(__file__).with_name("redteam_transaction_evasions.json")
CASES = json.loads(CASES_PATH.read_text())["cases"] if CASES_PATH.exists() else []


@pytest.mark.parametrize(
    "case",
    [pytest.param(c, id=c["id"], marks=pytest.mark.xfail(reason=c["reason"], strict=False)) for c in CASES],
)
def test_evasion_is_caught(case):
    outcome = replay_transaction_case(case)
    assert outcome.max_score >= REVIEW_THRESHOLD, outcome.suggestion


@pytest.mark.parametrize("case", [pytest.param(c, id=c["id"]) for c in CASES])
def test_evasion_still_steals_at_least_the_original_amount(case):
    """Not expected to fail: the recorded variant must still be a full theft."""
    outcome = replay_transaction_case(case)
    assert outcome.stolen >= case["original_total"] - 0.005
