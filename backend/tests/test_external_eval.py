"""PaySim evaluation on a 50-row fixture in PaySim's format: the mapping, rules
reported as not applicable, and profiles that never see later data."""

from __future__ import annotations

import csv
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from app import external_eval as ext
from app.models import Category
from app.registry_version import current_version
from app.rules import REVIEW_THRESHOLD, RULES

FIXTURE = Path(__file__).parent / "fixtures" / "paysim_50.csv"
REGULAR = "C1000000001"  # eight payments on day 1, then a same-hour payment and a 4,800 transfer on day 9


def _rows() -> list[ext.PaySimRow]:
    return list(ext.read_rows(FIXTURE))


def _scores(rows) -> dict[str, float]:
    # Some tests add made-up rows past step 400; on test rows the live design counts as frozen.
    frozen = current_version(RULES).version_id
    return dict(ext.evaluate(rows, keep_scores=True, frozen_version=frozen)["scores"])


def _id(rows, predicate) -> str:
    return f"paysim_{next(i for i, r in enumerate(rows) if predicate(r)):07d}"


# --- Mapping --------------------------------------------------------------------------


def test_fixture_has_fifty_rows_in_step_order():
    rows = _rows()
    assert len(rows) == 50
    assert [r.step for r in rows] == sorted(r.step for r in rows)


def test_step_type_name_and_amount_map_to_a_transaction():
    row = ext.PaySimRow(step=26, type="PAYMENT", amount=42.1, name_orig="C123", is_fraud=True)
    txn, reason = ext.to_transaction(row, 7)
    assert reason == ""
    assert txn.timestamp == datetime(2025, 1, 2, 1, 0)  # step 1 is 00:00 on day 1; one hour per step
    assert ext.timestamp_for(1) == datetime(2025, 1, 1, 0, 0)
    assert txn.user_id == "C123"
    assert txn.amount == 42.1
    assert txn.category == Category.RETAIL
    assert txn.transaction_id == "paysim_0000007"
    assert txn.is_fraud is False  # The label never reaches the rules.
    assert txn.merchant == txn.city == ext.NOT_AVAILABLE


@pytest.mark.parametrize(
    "kind, category",
    [("PAYMENT", Category.RETAIL), ("TRANSFER", Category.CASH_ADVANCE), ("CASH_OUT", Category.CASH_ADVANCE), ("DEBIT", Category.CASH_ADVANCE)],
)
def test_types_map_to_categories(kind, category):
    txn, _ = ext.to_transaction(ext.PaySimRow(1, kind, 10.0, "C1", False), 0)
    assert txn.category == category


def test_cash_in_and_zero_amounts_are_not_scored_and_say_why():
    txn, reason = ext.to_transaction(ext.PaySimRow(1, "CASH_IN", 10.0, "C1", False), 0)
    assert txn is None and "not spending" in reason
    txn, reason = ext.to_transaction(ext.PaySimRow(1, "TRANSFER", 0.0, "C1", True), 0)
    assert txn is None and reason == "Zero amount"
    result = ext.evaluate(FIXTURE)
    assert result["rows"] == 50 and result["scored"] == 48
    assert result["excluded"] == {"Cash in: money arriving, not spending": 2}


def test_labelled_fraud_that_is_not_scored_counts_as_missed():
    rows = [ext.PaySimRow(1, "PAYMENT", 20.0, "C1", False), ext.PaySimRow(2, "TRANSFER", 0.0, "C2", True)]
    result = ext.evaluate(rows)
    assert result["fraud"] == 1 and result["missed"] == 1
    assert result["current"].recall == 0.0


def test_balance_and_flag_columns_are_never_read(tmp_path):
    """Replace every balance and flag value with junk: nothing changes, so none is parsed."""
    garbled = tmp_path / "garbled.csv"
    with open(FIXTURE, newline="") as src, open(garbled, "w", newline="") as dst:
        reader, writer = csv.DictReader(src), None
        for record in reader:
            for column in ("oldbalanceOrg", "newbalanceOrig", "oldbalanceDest", "newbalanceDest", "isFlaggedFraud"):
                record[column] = "NOT-A-NUMBER"
            if writer is None:
                writer = csv.DictWriter(dst, fieldnames=reader.fieldnames)
                writer.writeheader()
            writer.writerow(record)
    original = ext.evaluate(FIXTURE, keep_scores=True)
    assert ext.evaluate(garbled, keep_scores=True) == original
    assert set(ext.COLUMNS) == {"step", "type", "amount", "nameOrig", "nameDest", "isFraud"}
    assert not set(ext.COLUMNS) & set(ext.LEAKING_COLUMNS)


def test_a_file_missing_columns_is_refused(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("step,type,amount\n1,PAYMENT,5.0\n")
    with pytest.raises(ValueError, match="missing columns"):
        list(ext.read_rows(bad))


# --- Not applicable, not zero ---------------------------------------------------------------


def test_rules_without_data_are_not_applicable_for_the_whole_dataset():
    reasons = ext.dataset_not_applicable()
    assert "location" in reasons["geographic_anomaly"]
    assert "hour" in reasons["velocity"]  # 30-minute window, hourly steps
    result = ext.evaluate(FIXTURE)
    by_rule = {a["rule"]: a for a in result["applicability"]}
    for name in ("geographic_anomaly", "velocity"):
        entry = by_rule[RULES[name].label]
        assert entry["not_applicable"] and entry["applicable_to"] == 0


def test_profile_rules_are_not_applicable_without_enough_history():
    txn, _ = ext.to_transaction(ext.PaySimRow(5, "TRANSFER", 181.0, "C2", True), 0)
    reasons = ext.not_applicable(txn, [], None)
    assert set(ext.PROFILE_RULES) <= set(reasons)
    assert "daily_spend_spike" in reasons
    assert "round_amount" not in reasons


def test_not_applicable_rules_are_left_out_of_scoring(monkeypatch):
    """A rule that does not apply is never called, so it cannot score, even as zero."""
    called: list[str] = []
    real = ext.assess

    def spy(txn, profile, prior, registry):
        called.append(",".join(sorted(registry)))
        return real(txn, profile, prior, registry)

    monkeypatch.setattr(ext, "assess", spy)
    ext.evaluate(FIXTURE)
    assert called and all("geographic_anomaly" not in names and "velocity" not in names for names in called)
    first_seen = [names for names in called if "amount_anomaly" not in names]
    assert len(first_seen) == 48 - 5  # Only five transactions have a profile.


def test_applicability_counts_match_history():
    result = ext.evaluate(FIXTURE)
    by_rule = {a["rule"]: a["applicable_to"] for a in result["applicability"]}
    assert by_rule[RULES["round_amount"].label] == 48
    # The regular customer's 6th, 7th and 8th payments, and both day-9 transactions.
    for name in ext.PROFILE_RULES:
        assert by_rule[RULES[name].label] == 5
    assert result["fraud_with_profile"] == 1


def test_report_lists_not_applicable_rules_and_does_not_score_them(tmp_path):
    out = tmp_path / "paysim.md"
    ext.main(["--path", str(FIXTURE), "--output", str(out)])
    report = out.read_text()
    assert "| Geographic anomaly | Not applicable: PaySim has no location data. |" in report
    assert "| Velocity | Not applicable:" in report
    for name in RULES:
        if "_" in name:  # One-word names ("velocity") read the same as their labels.
            assert name not in report  # Labels only, never identifiers.


# --- No future data ---------------------------------------------------------------------


def test_profile_uses_only_earlier_transactions():
    rows = _rows()
    prior = [ext.to_transaction(r, i)[0] for i, r in enumerate(rows) if r.name_orig == REGULAR and r.step < 200]
    profile = ext.profile_from(REGULAR, prior)
    assert len(prior) == 8
    assert profile.avg_amount == pytest.approx(sum(t.amount for t in prior) / 8)
    assert profile.typical_categories == [Category.RETAIL]
    assert (profile.active_hour_start, profile.active_hour_end) == (0, 7)
    assert ext.profile_from(REGULAR, prior[:4]) is None  # Fewer than five.


def test_scores_do_not_change_when_later_rows_change_or_disappear():
    rows = _rows()
    full = _scores(rows)
    for cut in (10, 25, 43, 49):
        truncated = _scores(rows[:cut])
        assert truncated == {k: v for k, v in full.items() if k in truncated}, cut
    # A huge later transaction for every customer changes nothing earlier.
    later = [ext.PaySimRow(744, "PAYMENT", 999_999.0, r.name_orig, False) for r in rows]
    with_future = _scores(rows + later)
    assert {k: with_future[k] for k in full} == full


def test_a_transaction_in_the_same_hour_is_not_history():
    rows = _rows()
    transfer = _id(rows, lambda r: r.name_orig == REGULAR and r.type == "TRANSFER")
    baseline = _scores(rows)[transfer]
    same_hour = [replace(r, amount=90_000.0) if (r.name_orig == REGULAR and r.step == 200 and r.type == "PAYMENT") else r for r in rows]
    assert _scores(same_hour)[transfer] == baseline


def test_rows_out_of_step_order_are_refused():
    rows = _rows()
    with pytest.raises(ValueError, match="step order"):
        ext.evaluate([rows[-1], *rows[:-1]])


# --- Metrics ---------------------------------------------------------------------------


def test_metrics_on_the_fixture():
    result = ext.evaluate(FIXTURE)
    current = result["current"]
    assert (current.fraud, current.true_positives, current.false_positives) == (3, 1, 0)
    assert current.recall == pytest.approx(1 / 3)
    assert current.precision == 1.0
    assert current.threshold == REVIEW_THRESHOLD
    assert [m.threshold for m in result["sweep"]] == sorted(ext.SWEEP_THRESHOLDS)
    assert dict(result["rules_on_caught"]) == {
        "Account drain": 1, "Amount anomaly": 1, "Category mismatch": 1, "Round amount": 1,
    }
    assert result["missed_patterns"][0][1] == 1 and "no earlier transactions" in result["missed_patterns"][0][0]
    assert result["missed_in_transfer_cash_out_pair"] == 2


def test_rules_are_not_modified():
    before = {name: (cfg.weight, repr(cfg.params)) for name, cfg in RULES.items()}
    ext.evaluate(FIXTURE)
    assert {name: (cfg.weight, repr(cfg.params)) for name, cfg in RULES.items()} == before
