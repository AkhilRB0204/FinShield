"""The account graph around a transaction, and the opt-in transfers in the generator."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import main as api
from app.generator import generate_dataset
from app.graph import neighborhood
from app.models import TransactionKind
from app.repository import InMemoryRepository

TODAY = date(2026, 12, 23)


@pytest.fixture(scope="module")
def transfers_repo():
    profiles, txns = generate_dataset(today=TODAY, transfers=True)
    return InMemoryRepository(profiles, txns)


def _mule_payments(repo, account="acct_9000"):
    return sorted((t for t in repo.list_transactions() if t.counterparty == account), key=lambda t: t.timestamp)


# --- Generator: default unchanged, transfers opt-in ---------------------------------


def test_the_default_dataset_has_no_transfers_and_ignores_the_switch():
    default = generate_dataset(today=TODAY)
    assert default == generate_dataset(today=TODAY, transfers=False)
    assert not any(t.kind == TransactionKind.TRANSFER or t.counterparty for t in default[1])


def test_transfers_only_add_transactions_and_keep_everything_else():
    key = lambda t: (t.user_id, t.timestamp, t.merchant, t.amount, t.is_fraud)
    default = sorted(map(key, generate_dataset(today=TODAY)[1]))
    with_transfers = generate_dataset(today=TODAY, transfers=True)[1]
    assert sorted(key(t) for t in with_transfers if t.kind != TransactionKind.TRANSFER) == default
    assert generate_dataset(today=TODAY, transfers=True) == generate_dataset(today=TODAY, transfers=True)


def test_each_mule_account_is_paid_by_three_customers_and_landlords_have_legitimate_fan_in():
    txns = generate_dataset(today=TODAY, transfers=True)[1]
    senders: dict[str, set] = {}
    for t in txns:
        if t.counterparty:
            senders.setdefault(t.counterparty, set()).add((t.user_id, t.is_fraud))
    for mule in ("acct_9000", "acct_9001"):
        assert len(senders[mule]) == 3 and all(fraud for _, fraud in senders[mule])
    # Legitimate fan-in exists too, often larger than a mule's: fan-in alone is no signal here.
    assert max(len(v) for k, v in senders.items() if k.startswith("acct_1")) > 3


# --- Graph: only what was known before ------------------------------------------------


def test_the_first_mule_payment_sees_no_other_senders_and_the_last_sees_two(transfers_repo):
    first, *_, last = _mule_payments(transfers_repo)
    a = neighborhood(transfers_repo, first.transaction_id)
    assert a["other_senders_to_payee"] == 0 and a["payee_never_paid_before"] is True
    b = neighborhood(transfers_repo, last.transaction_id)
    assert b["other_senders_to_payee"] == 2 and b["payee_never_paid_before"] is False
    assert {n["label"] for n in b["nodes"] if n["role"] == "payee"} == {"Account 9000"}


def test_no_later_transaction_is_drawn(transfers_repo):
    first, middle, last = _mule_payments(transfers_repo)
    g = neighborhood(transfers_repo, middle.transaction_id)
    drawn = {n["label"] for n in g["nodes"]}
    from app.ask import customer_label

    assert customer_label(last.user_id) not in drawn or last.user_id in (first.user_id, middle.user_id)
    assert all(e["last"] <= middle.timestamp.isoformat() for e in g["edges"])


def test_labels_are_readable_and_merchants_are_payees_without_transfers():
    repo = InMemoryRepository(*generate_dataset(today=TODAY))
    flagged = next(t for t in repo.list_transactions() if repo.is_flagged(t.transaction_id))
    g = neighborhood(repo, flagged.transaction_id)
    assert g["payee"] == {"label": flagged.merchant, "kind": "merchant"}
    for n in g["nodes"]:
        assert not n["label"].startswith(("user_", "acct_"))


def test_the_endpoint_needs_no_key_and_404s_unknown_transactions():
    client = TestClient(api.app)
    txn = api.get_repository().list_transactions(limit=1)[0]
    assert client.get(f"/transactions/{txn.transaction_id}/neighborhood").status_code == 200
    assert client.get("/transactions/txn_999999/neighborhood").status_code == 404


def test_demo_transfers_switch_reaches_the_store(monkeypatch):
    monkeypatch.setenv("DEMO_TRANSFERS", "1")
    monkeypatch.setenv("STORAGE", "memory")
    api._default_repository.cache_clear()
    try:
        repo = api._default_repository()
        assert any(t.kind == TransactionKind.TRANSFER for t in repo.list_transactions())
    finally:
        api._default_repository.cache_clear()
