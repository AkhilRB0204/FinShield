"""Transaction evasions the red team found.

Each case in ``redteam_transaction_evasions.json`` (written by
``python -m app.redteam --target transactions``) rebuilds one evasive variant
from seeds and asserts the detector catches it. They are marked xfail with the
reason the red team recorded.

When a rule change catches one, the next red-team run at seed 42 moves it to
``redteam_transaction_caught.json``. Those run here as ordinary tests: a later
change that lets one evade again fails the suite.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.redteam import replay_transaction_case
from app.rules import REVIEW_THRESHOLD

CASES_PATH = Path(__file__).with_name("redteam_transaction_evasions.json")
CAUGHT_PATH = Path(__file__).with_name("redteam_transaction_caught.json")


def _cases(path: Path) -> list[dict]:
    return json.loads(path.read_text())["cases"] if path.exists() else []


CASES = _cases(CASES_PATH)
CAUGHT = _cases(CAUGHT_PATH)


@pytest.mark.parametrize(
    "case",
    [pytest.param(c, id=c["id"], marks=pytest.mark.xfail(reason=c["reason"], strict=False)) for c in CASES],
)
def test_evasion_is_caught(case):
    outcome = replay_transaction_case(case)
    assert outcome.max_score >= REVIEW_THRESHOLD, outcome.suggestion


@pytest.mark.parametrize("case", [pytest.param(c, id=c["id"]) for c in CAUGHT])
def test_caught_evasion_stays_caught(case):
    outcome = replay_transaction_case(case)
    assert outcome.max_score >= REVIEW_THRESHOLD, outcome.suggestion


def test_no_case_is_both_evading_and_caught():
    assert not {c["id"] for c in CASES} & {c["id"] for c in CAUGHT}


@pytest.mark.parametrize("case", [pytest.param(c, id=c["id"]) for c in CASES + CAUGHT])
def test_evasion_still_steals_at_least_the_original_amount(case):
    """Not expected to fail: the recorded variant must still be a full theft."""
    outcome = replay_transaction_case(case)
    assert outcome.stolen >= case["original_total"] - 0.005
