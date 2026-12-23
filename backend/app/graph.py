"""The accounts around a transaction: who else paid the same payee, and who else the
customer paid, in the days before it.

A payee is the receiving account when the transaction names one (``counterparty``,
a transfer) and the merchant otherwise. Only transactions strictly before the
focal one are used, plus the focal one itself, so the picture is what was known
when it was scored. Read-only: nothing here changes a score, and no rule reads it.

Labels are for display ("Customer 009", "Account 9000"); merchant names are data
and are shown as text.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import timedelta
from typing import Any, Optional

from .ask import customer_label

WINDOW_DAYS = 7
MAX_NEIGHBOURS = 8  # per side, most recent activity first, so the picture stays readable


def account_label(account: str) -> str:
    m = re.fullmatch(r"acct_(\d+)", account)
    return f"Account {m.group(1)}" if m else "Account"


def _payee(txn) -> tuple[str, str, str]:
    """(node id, kind, label) for what the transaction paid."""
    if txn.counterparty:
        return f"account:{txn.counterparty}", "account", account_label(txn.counterparty)
    return f"merchant:{txn.merchant}", "merchant", txn.merchant


def neighborhood(repo: Any, transaction_id: str, window_days: int = WINDOW_DAYS) -> Optional[dict[str, Any]]:
    focal = repo.get_transaction(transaction_id)
    if focal is None:
        return None
    start = focal.timestamp - timedelta(days=window_days)
    earlier = [
        t for t in repo.list_transactions()
        if start <= t.timestamp < focal.timestamp and t.transaction_id != focal.transaction_id
    ]
    payee_id, payee_kind, payee_label = _payee(focal)
    customer_id = f"customer:{focal.user_id}"

    edges: dict[tuple[str, str], dict[str, Any]] = {}

    def add(txn) -> None:
        source = f"customer:{txn.user_id}"
        target = _payee(txn)[0]
        e = edges.setdefault((source, target), {"source": source, "target": target, "payments": 0, "flagged": 0,
                                                "total": 0.0, "last": txn.timestamp})
        e["payments"] += 1
        e["total"] = round(e["total"] + txn.amount, 2)
        e["flagged"] += bool(repo.is_flagged(txn.transaction_id))
        e["last"] = max(e["last"], txn.timestamp)

    # Others who paid the same payee (fan-in), and the customer's other payees (fan-out).
    same_payee = [t for t in earlier if _payee(t)[0] == payee_id and t.user_id != focal.user_id]
    own_other = [t for t in earlier if t.user_id == focal.user_id and _payee(t)[0] != payee_id]
    own_same = [t for t in earlier if t.user_id == focal.user_id and _payee(t)[0] == payee_id]

    def recent_groups(txns, key) -> set[str]:
        latest: dict[str, Any] = defaultdict(lambda: None)
        for t in txns:
            k = key(t)
            if latest[k] is None or t.timestamp > latest[k]:
                latest[k] = t.timestamp
        return {k for k, _ in sorted(latest.items(), key=lambda kv: kv[1], reverse=True)[:MAX_NEIGHBOURS]}

    keep_senders = recent_groups(same_payee, lambda t: t.user_id)
    keep_payees = recent_groups(own_other, lambda t: _payee(t)[0])
    for t in [focal, *own_same, *(t for t in same_payee if t.user_id in keep_senders),
              *(t for t in own_other if _payee(t)[0] in keep_payees)]:
        add(t)

    nodes: dict[str, dict[str, Any]] = {
        customer_id: {"id": customer_id, "kind": "customer", "label": customer_label(focal.user_id), "role": "customer"},
        payee_id: {"id": payee_id, "kind": payee_kind, "label": payee_label, "role": "payee"},
    }
    for uid in sorted(keep_senders):
        nid = f"customer:{uid}"
        nodes[nid] = {"id": nid, "kind": "customer", "label": customer_label(uid), "role": "other sender"}
    for t in own_other:
        nid, kind, label = _payee(t)
        if nid in keep_payees and nid not in nodes:
            nodes[nid] = {"id": nid, "kind": kind, "label": label, "role": "other payee"}

    distinct_senders = {t.user_id for t in same_payee}
    first_seen = not any(_payee(t)[0] == payee_id for t in repo.list_transactions() if t.timestamp < focal.timestamp)
    return {
        "transaction_id": focal.transaction_id,
        "window_days": window_days,
        "payee": {"label": payee_label, "kind": payee_kind},
        "other_senders_to_payee": len(distinct_senders),
        "payee_never_paid_before": first_seen,
        "other_payees_of_customer": len({_payee(t)[0] for t in own_other}),
        "shown_limit": MAX_NEIGHBOURS,
        "nodes": list(nodes.values()),
        "edges": [
            {**e, "last": e["last"].isoformat(), "focal": (e["source"], e["target"]) == (customer_id, payee_id)}
            for e in edges.values()
        ],
    }
