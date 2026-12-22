"""The account-drain rule, and the PaySim evaluation's guarantees around it."""

from __future__ import annotations

import ast
import csv
import random
import re
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app import external_eval as ev
from app.detection import assess, rule_account_drain
from app.generator import generate_dataset
from app.models import Category, Transaction, TransactionKind, UserProfile
from app.registry_version import current_version
from app.repository import InMemoryRepository
from app.rules import RULES, UNCORROBORATED_MAX_SCORE
from app.sql_repository import SqliteRepository, StoreError

APP = Path(__file__).resolve().parents[1] / "app"
T0 = datetime(2026, 1, 1, 9, 0)


def txn(i: int, amount: float, at: datetime, kind=TransactionKind.PAYMENT, to=None, user="cust_a") -> Transaction:
    return Transaction(
        transaction_id=f"t{i}", user_id=user, amount=amount, merchant="Shop", category=Category.RETAIL,
        timestamp=at, city="Chicago", state="IL", latitude=41.88, longitude=-87.63, kind=kind, counterparty=to,
    )


PROFILE = UserProfile(
    user_id="cust_a", home_city="Chicago", home_state="IL", home_latitude=41.88, home_longitude=-87.63,
    avg_amount=100.0, std_amount=20.0, typical_categories=[Category.RETAIL], active_hour_start=0, active_hour_end=23,
)


def history(amount: float = 100.0, n: int = 10, days: int = 20, payees=("shop_1", "shop_2")) -> list[Transaction]:
    """``n`` payments spread over ``days`` days, ending a day before T0 + days."""
    step = timedelta(days=days) / n
    return [txn(i, amount, T0 + i * step, to=payees[i % len(payees)]) for i in range(n)]


def later(prior: list[Transaction], hours: float = 24) -> datetime:
    return prior[-1].timestamp + timedelta(hours=hours)


def usual_month(prior: list[Transaction], at: datetime) -> float:
    p = RULES["account_drain"].params
    window_start = at - timedelta(hours=p["follow_window_hours"])
    days = min(p["baseline_days"], (window_start - prior[0].timestamp).total_seconds() / 86_400)
    return sum(t.amount for t in prior if window_start - timedelta(days=days) <= t.timestamp < window_start) / days * 30


# --- The rule ----------------------------------------------------------------------------------


def test_fires_on_a_drain_to_a_new_payee():
    prior = history()
    at = later(prior)
    drain = txn(99, 2 * usual_month(prior, at), at, TransactionKind.TRANSFER, to="never_seen")
    flag = rule_account_drain(drain, PROFILE, prior)
    assert flag is not None
    assert flag.rule == "account_drain"
    assert flag.severity == pytest.approx(0.8 + RULES["account_drain"].params["new_payee_bonus"])
    assert "never paid before" in flag.detail
    assert not re.search(r"\b[a-z]+_[a-z_]+\b", flag.detail)
    assert "fraud" not in flag.detail.lower()
    # On its own it reaches the review threshold, and as a corroborating rule it is not capped at 45.
    assessment = assess(drain, PROFILE, prior, {"account_drain": RULES["account_drain"]})
    assert assessment.risk_score >= 30


def test_fires_on_a_quick_cash_out_after_a_transfer_and_speed_raises_severity():
    prior = history(payees=("shop_1", "friend"))
    at = later(prior)
    month = usual_month(prior, at)
    transfer = txn(98, 0.3 * month, at, TransactionKind.TRANSFER, to="friend")  # known payee: no flag on its own
    assert rule_account_drain(transfer, PROFILE, prior) is None
    soon = txn(99, 0.6 * month, at + timedelta(hours=1), TransactionKind.CASH_OUT)
    late = txn(99, 0.6 * month, at + timedelta(hours=5), TransactionKind.CASH_OUT)
    too_late = txn(99, 0.6 * month, at + timedelta(hours=7), TransactionKind.CASH_OUT)
    soon_flag = rule_account_drain(soon, PROFILE, prior + [transfer])
    late_flag = rule_account_drain(late, PROFILE, prior + [transfer])
    assert soon_flag is not None and late_flag is not None
    assert soon_flag.severity > late_flag.severity
    assert "cash-out 1.0 hours after a transfer" in soon_flag.detail
    # Outside the follow window it is no longer a quick cash-out, and it fails the behavioural test.
    assert rule_account_drain(too_late, PROFILE, prior + [transfer]) is None


def test_severity_rises_with_the_share_drained():
    prior = history()
    at = later(prior)
    month = usual_month(prior, at)
    severities = [
        rule_account_drain(txn(99, share * month, at, TransactionKind.TRANSFER, to="new"), PROFILE, prior).severity
        for share in (0.6, 1.0, 1.5)
    ]
    assert severities == sorted(severities) and len(set(severities)) == 3


def test_a_normal_large_transfer_for_a_high_spending_customer_does_not_fire():
    """$15,000 is a lot of money, but not for a customer who spends $60,000 a month."""
    prior = history(amount=40_000.0, n=30, days=20)
    at = later(prior)
    assert usual_month(prior, at) > 50_000
    big = txn(99, 15_000.0, at, TransactionKind.TRANSFER, to="new_supplier")
    assert rule_account_drain(big, PROFILE, prior) is None


def test_a_large_transfer_to_a_known_payee_does_not_fire():
    """Size alone is Amount anomaly's job: the drain rule needs a behavioural signal."""
    prior = history(payees=("landlord",))
    at = later(prior)
    rent = txn(99, 3 * usual_month(prior, at), at, TransactionKind.TRANSFER, to="landlord")
    assert rule_account_drain(rent, PROFILE, prior) is None


@pytest.mark.parametrize("n, days", [(4, 20), (10, 5)])
def test_cold_start_customers_are_not_judged(n, days):
    prior = history(n=n, days=days)
    at = later(prior)
    drain = txn(99, 1_000_000.0, at, TransactionKind.TRANSFER, to="new")
    assert rule_account_drain(drain, PROFILE, prior) is None


def test_payments_never_trigger_it():
    prior = history()
    at = later(prior)
    assert rule_account_drain(txn(99, 1_000_000.0, at, TransactionKind.PAYMENT, to="new"), PROFILE, prior) is None


def test_it_corroborates_and_the_generated_data_never_reaches_it():
    assert RULES["account_drain"].corroborates is True
    assert UNCORROBORATED_MAX_SCORE < 100
    _, transactions = generate_dataset(seed=42)
    assert {t.kind for t in transactions} == {TransactionKind.PAYMENT}


# --- Storage -----------------------------------------------------------------------------------


def test_both_stores_keep_kind_and_payee(tmp_path):
    profiles, transactions = generate_dataset(seed=7)
    first = transactions[0].model_copy(update={"kind": TransactionKind.TRANSFER, "counterparty": "acct_1"})
    data = (profiles, [first, *transactions[1:]])
    sql, memory = SqliteRepository(*data), InMemoryRepository(*data)
    # Stores enrich before scoring: the first payment to acct_1 is to a payee no one has paid before.
    expected = first.model_copy(update={"destination_first_seen": True})
    assert sql.get_transaction(first.transaction_id) == memory.get_transaction(first.transaction_id) == expected


def test_a_store_without_the_new_columns_is_refused(tmp_path):
    path = str(tmp_path / "old.db")
    SqliteRepository(*generate_dataset(seed=7), path=path)
    import sqlite3

    db = sqlite3.connect(path)
    db.execute("ALTER TABLE transactions DROP COLUMN counterparty")
    db.commit()
    db.close()
    with pytest.raises(StoreError, match="older FinShield.*transactions.counterparty"):
        SqliteRepository.open(path)


# --- PaySim: the leaking columns are never read ------------------------------------------------

HEADER = ["step", "type", "amount", "nameOrig", "oldbalanceOrg", "newbalanceOrig", "nameDest",
          "oldbalanceDest", "newbalanceDest", "isFraud", "isFlaggedFraud"]


def _rows():
    """A drain customer (history before step 401, drain at 450), a high spender
    (large transfer at 450 that should not fire) and some one-off rows."""
    rows = []
    for k, step in enumerate((230, 260, 290, 320, 350, 380)):
        rows.append([step, "PAYMENT", 100.0, "C1", 0, 0, f"M{k}", 0, 0, 0, 0])
        rows.append([step, "PAYMENT", 40_000.0, "C2", 0, 0, f"M{k + 10}", 0, 0, 0, 0])
    rows += [
        [10, "TRANSFER", 5_000.0, "C9", 0, 0, "C99", 0, 0, 1, 0],
        [300, "CASH_OUT", 700.0, "C8", 0, 0, "C88", 0, 0, 0, 0],
        [450, "TRANSFER", 3_000.0, "C1", 0, 0, "C777", 0, 0, 1, 0],
        [450, "TRANSFER", 15_000.0, "C2", 0, 0, "C778", 0, 0, 0, 0],
        [455, "CASH_OUT", 900.0, "C7", 0, 0, "C779", 0, 0, 1, 0],
    ]
    return sorted(rows, key=lambda r: r[0])


def _write(path: Path, rows, scramble: bool = False) -> Path:
    rng = random.Random(7)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for r in rows:
            r = list(r)
            if scramble:
                for col in ev.LEAKING_COLUMNS:
                    i = HEADER.index(col)
                    r[i] = rng.choice([0, 1, rng.uniform(-1e9, 1e9), "garbage"]) if col != "isFlaggedFraud" else rng.choice([0, 1])
            w.writerow(r)
    return path


def _metrics(result):
    keys = ("rows", "scored", "fraud", "legitimate_scored", "account_drain", "missed", "excluded")
    return {k: result[k] for k in keys} | {"current": asdict(result["current"]), "sweep": [asdict(m) for m in result["sweep"]]}


FROZEN = lambda: current_version(RULES).version_id  # noqa: E731


def test_leaking_columns_are_not_in_the_columns_read():
    assert not set(ev.COLUMNS) & set(ev.LEAKING_COLUMNS)
    assert set(ev.LEAKING_COLUMNS) | set(ev.COLUMNS) == set(HEADER)


def test_scrambling_the_leaking_columns_changes_nothing(tmp_path):
    clean = _write(tmp_path / "clean.csv", _rows())
    noisy = _write(tmp_path / "noisy.csv", _rows(), scramble=True)
    for split in ("all", "tuning", "held-out"):
        a = ev.evaluate(clean, split=split, min_history=5, frozen_version=FROZEN())
        b = ev.evaluate(noisy, split=split, min_history=5, frozen_version=FROZEN())
        assert _metrics(a) == _metrics(b), split
    # And the fixture is meaningful: the drain fires on it.
    assert ev.evaluate(clean, split="held-out", frozen_version=FROZEN())["account_drain"]["fired_on_fraud"] == 1


def test_no_application_code_mentions_the_leaking_columns():
    """Only external_eval.LEAKING_COLUMNS may name them, so no future code can quietly read one."""
    names = set(ev.LEAKING_COLUMNS)
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)
        }
        allowed: set[int] = set()
        if path.name == "external_eval.py":
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "LEAKING_COLUMNS" for t in node.targets):
                    allowed |= {id(e) for e in node.value.elts}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings | allowed:
                assert not any(n in node.value for n in names), f"{path.name} mentions a leaking column: {node.value!r}"


def test_account_names_are_only_compared_never_interpreted(tmp_path):
    rows = _rows()
    rng = random.Random(3)
    names = {r[3] for r in rows} | {r[6] for r in rows}
    renamed = dict(zip(sorted(names), (f"acct{rng.randrange(10**9):09d}" for _ in names)))
    swapped = [[*r[:3], renamed[r[3]], *r[4:6], renamed[r[6]], *r[7:]] for r in rows]
    a = ev.evaluate(_write(tmp_path / "a.csv", rows), split="held-out", frozen_version=FROZEN())
    b = ev.evaluate(_write(tmp_path / "b.csv", swapped), split="held-out", frozen_version=FROZEN())
    assert _metrics(a) == _metrics(b)


# --- PaySim: the time split --------------------------------------------------------------------


def test_a_tuning_run_never_reads_past_step_400(tmp_path):
    path = _write(tmp_path / "f.csv", _rows())
    with open(path, "a", newline="") as f:
        csv.writer(f).writerow([401, "PAYMENT", "not-a-number", "C1", 0, 0, "M1", 0, 0, 0, 0])
    result = ev.evaluate(path, split="tuning")
    assert result["steps"] == (1, 400)
    with pytest.raises(ValueError):  # the same file breaks a run that does read past 400
        ev.evaluate(path, split="held-out", frozen_version=FROZEN())


def test_held_out_needs_the_frozen_design(tmp_path):
    path = _write(tmp_path / "f.csv", _rows())
    for frozen in (None, "0000000000000000"):
        with pytest.raises(ev.DesignNotFrozen):
            ev.evaluate(path, split="held-out", frozen_version=frozen)
    # A "before" registry is still allowed: the gate protects the live design.
    before = {n: c for n, c in RULES.items() if n != "account_drain"}
    assert ev.evaluate(path, split="held-out", rules=before, frozen_version=FROZEN())["account_drain"]["fired_on_fraud"] == 0


def test_held_out_counts_only_its_own_rows_and_history_has_no_labels(tmp_path):
    path = _write(tmp_path / "f.csv", _rows())
    result = ev.evaluate(path, split="held-out", frozen_version=FROZEN())
    assert result["rows"] == 3  # steps 450, 450, 455
    assert result["fraud"] == 2
    fraud_row = ev.PaySimRow(step=10, type="TRANSFER", amount=5.0, name_orig="C9", name_dest="C99", is_fraud=True)
    assert ev.to_transaction(fraud_row, 0)[0].is_fraud is False


def test_the_lower_bound_run_ignores_earlier_history(tmp_path):
    path = _write(tmp_path / "f.csv", _rows())
    with_history = ev.evaluate(path, split="held-out", frozen_version=FROZEN())
    without = ev.evaluate(path, split="held-out", frozen_version=FROZEN(), history_from_step=401)
    assert with_history["account_drain"]["fired_on_fraud"] == 1
    assert without["account_drain"]["fired_on_fraud"] == 0
    assert without["account_drain"]["fraud_with_no_history"] == without["account_drain"]["money_out_fraud"] == 2
    # The high spender's large transfer never fires.
    assert with_history["account_drain"]["fired_on_legitimate"] == 0


def test_any_run_that_reaches_a_held_out_row_needs_the_freeze(tmp_path):
    path = _write(tmp_path / "f.csv", _rows())
    with pytest.raises(ev.DesignNotFrozen):
        ev.evaluate(path)  # "all" reaches step 450
    # A single command-line run never passes the freeze, so it cannot read held-out rows either.
    ev.freeze_design(tmp_path / "freeze.json")
    assert ev.main(["--path", str(path), "--freeze-path", str(tmp_path / "freeze.json")]) == 1
    assert ev.main(["--path", str(path), "--split", "tuning"]) == 0  # and writes nothing without --output
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f.csv", "freeze.json"]


# --- PaySim: freeze, held-out once, report -----------------------------------------------------

EXPERIMENT = {
    v: {"flagged_fraud": 2, "flagged_legitimate": 50, "fraud": 4, "fraud_transfers": 2, "legitimate": 1000,
        "legitimate_transfers": 400, "recall": 0.5, "recall_on_transfers": 1.0, "precision": 2 / 52,
        "false_positive_rate": 0.05, "false_positive_rate_on_transfers": 0.125}
    for v in ("A", "B")
}


def _report(tmp_path):
    from app.evaluate import evaluate as generated

    path = _write(tmp_path / "f.csv", _rows())
    small = [generate_dataset(seed=42)]
    return ev.run_report(
        path, freeze_path=tmp_path / "freeze.json", experiment=lambda p: EXPERIMENT,
        generated=lambda reg: generated(reg, datasets=small),
    )


def test_the_report_needs_a_freeze_and_runs_held_out_once(tmp_path):
    with pytest.raises(ev.FreezeError, match="No design freeze"):
        _report(tmp_path)
    record = ev.freeze_design(tmp_path / "freeze.json")
    assert record["version_id"] == FROZEN() and record["held_out_run_on"] is None
    saved = _report(tmp_path)
    assert ev.read_freeze(tmp_path / "freeze.json")["held_out_run_on"] == saved["freeze"]["held_out_run_on"]
    with pytest.raises(ev.FreezeError, match="already run"):
        _report(tmp_path)
    # Refreezing the same design is harmless; it keeps the record of the held-out run.
    assert ev.freeze_design(tmp_path / "freeze.json")["held_out_run_on"] is not None


def test_the_report_renders_from_saved_numbers_without_identifiers_or_verdicts(tmp_path):
    import json

    ev.freeze_design(tmp_path / "freeze.json")
    saved = json.loads(json.dumps(_report(tmp_path)))  # exactly what --render reads back
    text = ev.comparison_markdown(saved)
    for heading in ("## Before and after Account drain", "## Held-out compared with tuning", "## Generated data",
                    "## Cold-start blind spot", "### Why it is not shipped", "### What a real bank would use instead"):
        assert heading in text
    assert "| Held-out | " in text and "| Tuning | " in text
    for name in RULES:
        if "_" in name:
            assert name not in text
    for column in ev.LEAKING_COLUMNS:
        assert column not in text
    assert "is fraud" not in text.lower() and "fraudulent transaction" not in text.lower()
    # The fixture's drain fires on held-out, so held-out is not reported as worse than a zero-recall tuning set.
    assert "Held-out results are much worse" not in text and "no worse than tuning" in text
    out = tmp_path / "paysim.md"
    (tmp_path / "results.json").write_text(json.dumps(saved))
    assert ev.main(["--render", "--results-path", str(tmp_path / "results.json"), "--output", str(out)]) == 0
    assert out.read_text() == text


def test_held_out_verdict_says_plainly_when_held_out_is_much_worse():
    tuning = ev.Metrics(30, fraud=100, legitimate=1000, true_positives=40, false_positives=1)
    held_out = ev.Metrics(30, fraud=100, legitimate=1000, true_positives=10, false_positives=9)
    verdict = ev._held_out_verdict(tuning, held_out)
    assert "Held-out results are much worse than tuning" in verdict
    assert "false-positive rate is much worse" in verdict
