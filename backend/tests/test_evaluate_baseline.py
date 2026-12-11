"""The evaluation gate: comparison against a baseline, reading and writing it.

No test here compares the live detector with the committed baseline. That is
the CI gate's job (``python -m app.evaluate --check-baseline``), and a test
doing it would make the tuning agent's test-suite check reject every
improvement it proposes.
"""

from __future__ import annotations

import json

import pytest

from app import evaluate as ev
from app.evaluate import Metrics


def metrics(caught=40, episodes=40, fps=1, legitimate=28067, threshold=30) -> Metrics:
    return Metrics(
        threshold=threshold, episodes=episodes, episodes_caught=caught, legitimate=legitimate,
        false_positives=fps, fraud_transactions=0, fraud_transactions_flagged=0,
    )


BASE = ev.baseline_record(metrics())


def test_unchanged_passes():
    result = ev.compare_to_baseline(BASE, metrics())
    assert result.passed and not result.failures and not result.improvements
    assert "| Episode recall | 40 of 40 (100.0%) | 40 of 40 (100.0%) | unchanged |" in result.table


def test_recall_drop_fails():
    result = ev.compare_to_baseline(BASE, metrics(caught=39))
    assert not result.passed
    assert result.failures == ("episode recall dropped from 40 of 40 (100.0%) to 39 of 40 (97.5%)",)
    assert "| worse |" in result.table


def test_false_positive_rise_fails():
    result = ev.compare_to_baseline(BASE, metrics(fps=2))
    assert not result.passed
    assert result.failures == ("false positives rose from 1 to 2",)


def test_both_failures_are_reported():
    assert len(ev.compare_to_baseline(BASE, metrics(caught=30, fps=9)).failures) == 2


def test_improvements_pass_and_are_named():
    result = ev.compare_to_baseline(ev.baseline_record(metrics(caught=39, fps=3)), metrics(caught=40, fps=1))
    assert result.passed
    assert result.improvements == ("episode recall", "false positives")


def test_recall_is_compared_exactly_not_by_rounded_percentage():
    # All of these display as 99.9%; only the exact fractions tell them apart.
    base = ev.baseline_record(metrics(caught=999, episodes=1000))
    assert not ev.compare_to_baseline(base, metrics(caught=9989, episodes=10000)).passed  # 99.89% < 99.9%
    assert ev.compare_to_baseline(base, metrics(caught=9990, episodes=10000)).passed  # equal fractions
    assert ev.compare_to_baseline(base, metrics(caught=1000, episodes=1001)).passed  # 99.90..% > 99.9%


def test_more_episodes_at_the_same_rate_passes():
    assert ev.compare_to_baseline(BASE, metrics(caught=50, episodes=50)).passed


def test_threshold_or_seed_change_fails_until_the_baseline_is_updated():
    assert "review threshold changed" in ev.compare_to_baseline(BASE, metrics(threshold=35)).failures[0]
    moved = ev.compare_to_baseline(BASE, metrics(), seeds=(1, 2))
    assert not moved.passed and "seeds changed" in moved.failures[0]


def test_baseline_round_trip(tmp_path):
    path = ev.write_baseline(BASE, tmp_path / "evaluation" / "baseline.json")
    assert ev.read_baseline(path) == json.loads(json.dumps(BASE))
    assert path.read_text().endswith("\n")


@pytest.mark.parametrize(
    "content, message",
    [
        (None, "No baseline"),
        ("{not json", "not valid JSON"),
        ("[]", "must be a JSON object"),
        ('{"seeds": [42], "threshold": 30, "episodes": 40, "episodes_caught": 40, "legitimate": 1}', "'false_positives'"),
        (json.dumps({**BASE, "false_positives": "1"}), "'false_positives'"),
        (json.dumps({**BASE, "episodes": True}), "'episodes'"),
    ],
)
def test_bad_baselines_are_refused_clearly(tmp_path, content, message):
    path = tmp_path / "baseline.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(ev.BaselineError, match=message):
        ev.read_baseline(path)


def test_check_and_update_from_the_command_line(tmp_path, monkeypatch, capsys):
    current = {"m": metrics()}
    monkeypatch.setattr(ev, "evaluate", lambda **kwargs: current["m"])
    path = tmp_path / "baseline.json"

    assert ev.main(["--check-baseline", "--baseline", str(path)]) == 1
    assert "No baseline" in capsys.readouterr().out

    assert ev.main(["--update-baseline", "--baseline", str(path)]) == 0
    assert ev.read_baseline(path)["false_positives"] == 1
    assert ev.main(["--check-baseline", "--baseline", str(path)]) == 0
    assert "**PASS:**" in capsys.readouterr().out

    current["m"] = metrics(fps=4)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert ev.main(["--check-baseline", "--baseline", str(path)]) == 1
    out = capsys.readouterr().out
    assert "**FAIL:** false positives rose from 1 to 4." in out
    assert "::error title=Evaluation gate::False positives rose from 1 to 4." in out
    # The check never rewrites the baseline.
    assert ev.read_baseline(path)["false_positives"] == 1

    current["m"] = metrics(fps=0)
    assert ev.main(["--check-baseline", "--baseline", str(path)]) == 0
    assert "::notice title=Evaluation gate::Better than the baseline on false positives" in capsys.readouterr().out
    assert ev.read_baseline(path)["false_positives"] == 1  # an improvement is never recorded silently


def test_check_and_update_are_exclusive():
    with pytest.raises(SystemExit):
        ev.main(["--check-baseline", "--update-baseline"])
