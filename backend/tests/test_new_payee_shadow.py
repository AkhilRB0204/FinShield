"""The bank-wide new-payee signal: enrichment, the two shadow-only rules, audit
and replay, and the PaySim shadow evaluation. No PaySim file is read here."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from app import paysim_shadow as ps
from app.detection import assess, assess_all
from app.enrichment import DestinationMemory, enrich_destinations
from app.external_eval import PEER_BASELINE_PATH, PaySimRow, evaluate
from app.generator import generate_dataset
from app.models import Category, Transaction, TransactionKind, UserProfile
from app.replay import replay
from app.repository import InMemoryRepository
from app.rules import PEER_TRANSFER_BASELINE, REVIEW_THRESHOLD, RULES, SHADOW_RULES
from app.sql_repository import SqliteRepository

BIG = PEER_TRANSFER_BASELINE["amount"]
T0 = datetime(2026, 1, 1)
# A profile against which the test amounts are not anomalous, as for a PaySim customer
# without enough history (where Amount anomaly cannot judge at all).
PROFILE = UserProfile(user_id="u", home_city="X", home_state="X", home_latitude=0.0, home_longitude=0.0,
                      avg_amount=BIG * 10, std_amount=BIG * 10, typical_categories=[list(Category)[0]],
                      active_hour_start=0, active_hour_end=23)
# An established customer's profile: usual spending around 100.
ESTABLISHED = PROFILE.model_copy(update={"avg_amount": 100.0, "std_amount": 10.0})


def _txn(i, amount, first_seen, kind=TransactionKind.TRANSFER, user="u", dest="d", hours=0):
    return Transaction(transaction_id=f"t{i}", user_id=user, amount=amount, merchant="m", category=list(Category)[0],
                       timestamp=T0 + timedelta(hours=hours), city="X", state="X", latitude=0.0, longitude=0.0,
                       kind=kind, counterparty=dest, destination_first_seen=first_seen)


SHADOW = ps.shadow_registry()


def _score(txn, prior=(), rules=SHADOW, profile=PROFILE):
    return assess(txn, profile, list(prior), rules)


# --- Enrichment ---------------------------------------------------------------------------


def test_a_destination_is_known_only_after_its_slot_ends():
    m = DestinationMemory()
    assert m.observe(1, "a") is True
    assert m.observe(1, "a") is True  # same slot: not yet known
    assert m.observe(2, "a") is False
    assert m.observe(2, None) is None
    with pytest.raises(ValueError):
        m.observe(1, "b")


def test_enrichment_is_deterministic_and_order_independent():
    txns = [_txn(i, 10, None, dest=d, hours=h) for i, (d, h) in enumerate([("a", 0), ("a", 1), ("b", 1), ("b", 2)])]
    a = enrich_destinations(txns)
    b = enrich_destinations(list(reversed(txns)))
    assert [t.destination_first_seen for t in a] == [t.destination_first_seen for t in b] == [True, False, True, False]


# --- The two rules --------------------------------------------------------------------------


def test_neither_signal_flags_alone():
    large_known_payee = _score(_txn(1, BIG, False))
    assert [f.rule for f in large_known_payee.flags] == ["new_customer_large_transfer"]
    assert large_known_payee.risk_score < REVIEW_THRESHOLD
    small_new_payee = _score(_txn(2, BIG - 0.01, True))
    assert small_new_payee.flags == [] or all(f.rule not in SHADOW_RULES for f in small_new_payee.flags)


def test_a_large_transfer_to_a_first_time_payee_from_a_new_customer_is_flagged():
    a = _score(_txn(1, BIG, True))
    assert {f.rule for f in a.flags} == {"new_customer_large_transfer", "first_time_payee"}
    assert a.risk_score == 35.0 and a.risk_score >= REVIEW_THRESHOLD


def test_only_transfers_count():
    assert not any(f.rule in SHADOW_RULES for f in _score(_txn(1, BIG, True, kind=TransactionKind.CASH_OUT)).flags)


def test_an_established_customer_needs_an_amount_anomaly():
    prior = [_txn(100 + i, 100.0, False, hours=-(i + 1)) for i in range(10)]
    ordinary = _score(_txn(1, 105.0, True), prior, profile=ESTABLISHED)
    assert not any(f.rule == "first_time_payee" for f in ordinary.flags)
    unusual = _score(_txn(2, 5000.0, True), prior, profile=ESTABLISHED)
    assert any(f.rule == "first_time_payee" for f in unusual.flags)
    assert not any(f.rule == "new_customer_large_transfer" for f in unusual.flags)


def test_flag_details_have_no_identifiers():
    for f in _score(_txn(1, BIG, True)).flags:
        assert "_" not in f.detail and "fraud" not in f.detail.lower()


# --- Live decisions stay identical ------------------------------------------------------------


def test_live_registry_has_no_shadow_rules():
    assert not set(SHADOW_RULES) & set(RULES)


def test_enrichment_does_not_change_a_live_score():
    profiles, txns = generate_dataset(seed=7)
    plain = assess_all(txns, profiles, RULES)
    enriched = {t.transaction_id: t for t in enrich_destinations(txns)}
    again = assess_all([enriched[t.transaction_id] for t in txns], profiles, RULES)
    assert [(a.risk_score, a.flags) for a in plain] == [(a.risk_score, a.flags) for a in again]


def test_the_registry_baseline_is_the_frozen_95th_percentile():
    frozen = json.loads(PEER_BASELINE_PATH.read_text())
    assert frozen["labels_read"] is False and frozen["steps"] == [1, 400]
    assert PEER_TRANSFER_BASELINE["amount"] == frozen["percentiles"]["95"]
    assert all(c.params["peer_baseline"]["amount"] == frozen["percentiles"]["95"] for c in SHADOW_RULES.values())


# --- Audit and replay ---------------------------------------------------------------------------


def _store_txns():
    """Generated data with payees: the generator sets none, so every third
    transaction pays one of a few accounts."""
    profiles, txns = generate_dataset(seed=3)
    txns = [t.model_copy(update={"counterparty": f"acct{i % 7}"}) if i % 3 == 0 else t for i, t in enumerate(txns)]
    return profiles, txns


def test_audit_records_carry_the_enrichment_and_both_stores_agree(tmp_path):
    profiles, txns = _store_txns()
    mem = InMemoryRepository(profiles, txns)
    sql = SqliteRepository(profiles, txns, path=str(tmp_path / "s.db"))
    assert any(mem.list_audit(t.transaction_id)[0].destination_first_seen is not None for t in txns)
    for t in txns[:200]:
        m, s = mem.list_audit(t.transaction_id)[0], sql.list_audit(t.transaction_id)[0]
        assert m.destination_first_seen == s.destination_first_seen == mem.get_transaction(t.transaction_id).destination_first_seen
        assert sql.get_transaction(t.transaction_id).destination_first_seen == m.destination_first_seen


def test_replay_uses_the_recorded_value_not_a_recomputed_one():
    profiles, txns = _store_txns()
    last = max(txns, key=lambda t: t.timestamp)
    big = last.model_copy(update={
        "transaction_id": "txn_999999", "amount": 50_000.0, "kind": TransactionKind.TRANSFER,
        "counterparty": "never_paid_account", "timestamp": last.timestamp + timedelta(hours=1),
    })
    repo = InMemoryRepository(profiles, [*txns, big], rules=SHADOW)
    record = repo.list_audit("txn_999999")[0]
    assert record.destination_first_seen is True
    assert any(f.rule == "first_time_payee" for f in record.flags)
    # The bank's state moved on: recomputed now, the payee would no longer be new.
    stored = repo.get_transaction("txn_999999")
    repo._transaction_by_id["txn_999999"] = stored.model_copy(update={"destination_first_seen": False})
    result = replay(record, repo, SHADOW)
    assert not result.differs
    assert any(f.rule == "first_time_payee" for f in result.current.flags)


# --- PaySim shadow evaluation ---------------------------------------------------------------------


def _rows():
    rows = []
    # A new customer's large transfer to a never-seen account (labelled fraud), and the same
    # destination paid again later by someone else (legitimate, no longer first seen).
    rows.append(PaySimRow(step=1, type="TRANSFER", amount=BIG, name_orig="C1", name_dest="C9", is_fraud=True))
    rows.append(PaySimRow(step=2, type="TRANSFER", amount=BIG, name_orig="C2", name_dest="C9", is_fraud=False))
    rows.append(PaySimRow(step=2, type="PAYMENT", amount=50.0, name_orig="C3", name_dest="M1", is_fraud=False))
    return rows


def test_shadow_and_live_are_scored_in_one_pass_and_live_is_unchanged():
    r = evaluate(_rows(), split="tuning", rules=SHADOW, baseline_rules=RULES)
    s = ps._summary(r)
    assert s["with_signal"]["caught"] == 1 and s["without_signal"]["caught"] == 0
    assert s["with_signal"]["false_positives"] == 0
    assert s["differs_without_shadow_rule"] == 0
    assert s["fraud_transfers_first_seen"] == 1 and s["legitimate_transfers_first_seen"] == 0


def test_acceptance_needs_better_recall_and_the_fp_limit():
    def summary(caught, base, fp, legit=100_000):
        side = lambda c, f: {"caught": c, "fraud": 10, "recall": c / 10, "false_positives": f, "legitimate": legit,
                             "false_positive_rate": f / legit, "precision": 0, "transfers_caught": c,
                             "transfer_false_positives": f}
        return {"with_signal": side(caught, fp), "without_signal": side(base, 0), "legitimate_transfers": 1000,
                "differs_without_shadow_rule": 0}
    assert ps.acceptance(summary(3, 0, 100))["meets_criteria"]          # 0.100%: at the limit
    assert not ps.acceptance(summary(3, 0, 101))["meets_criteria"]      # just over
    assert not ps.acceptance(summary(0, 0, 0))["meets_criteria"]        # no recall gain


def test_the_held_out_run_is_refused_twice_and_after_a_rule_change(tmp_path, monkeypatch):
    path = tmp_path / "freeze.json"
    ps.freeze_shadow_design(path)
    monkeypatch.setattr(ps, "evaluate", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError, match="stop"):
        ps.run_held_out(_rows(), freeze_path=path)  # the freeze is marked used before any row is read
    assert json.loads(path.read_text())["held_out_run_on"]
    with pytest.raises(ps.ShadowFreezeError, match="already"):
        ps.run_held_out(_rows(), freeze_path=path)
    with pytest.raises(ps.ShadowFreezeError, match="already"):
        ps.freeze_shadow_design(path)


def test_the_held_out_gate_is_given_this_freezes_live_version(tmp_path, monkeypatch):
    path = tmp_path / "freeze.json"
    record = ps.freeze_shadow_design(path)
    seen = {}

    def fake_evaluate(source, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop")

    monkeypatch.setattr(ps, "evaluate", fake_evaluate)
    with pytest.raises(RuntimeError):
        ps.run_held_out(_rows(), freeze_path=path)
    assert seen["frozen_version"] == record["live_version"] and seen["split"] == "held-out"
