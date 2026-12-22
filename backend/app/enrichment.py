"""Enrichment: facts about a transaction that need bank-wide state.

Every rule judges one customer against that customer's own history. A few
signals need to know about the whole bank instead, such as whether anyone has
ever sent money to a destination account. Those facts are computed here, in one
deterministic pass in time order, and written onto the transaction as plain
fields *before* it is scored. Rules read the field; they never see bank-wide
state, so a rule's output depends only on the transaction, the customer's
profile and the customer's own history.

``destination_first_seen`` is True when no transaction in a strictly earlier
time slot sent money to the transaction's ``counterparty``. Transactions in the
same slot do not see each other, because the order within a slot is not
meaningful (PaySim records hours, not minutes).
"""

from __future__ import annotations

from typing import Hashable, Iterable, Optional

from .models import Transaction


class DestinationMemory:
    """Which accounts have received money in an earlier time slot.

    Call ``observe`` once per transaction, in slot order. It returns the
    enrichment value for that transaction, then remembers its destination; the
    destination becomes known to later slots only once the slot is over."""

    def __init__(self) -> None:
        self._received: set[str] = set()
        self._this_slot: list[str] = []
        self._slot: Optional[Hashable] = None

    def observe(self, slot: Hashable, destination: Optional[str]) -> Optional[bool]:
        if slot != self._slot:
            if self._slot is not None and slot < self._slot:  # type: ignore[operator]
                raise ValueError("Transactions must be observed in time order.")
            self._received.update(self._this_slot)
            self._this_slot, self._slot = [], slot
        if not destination:
            return None
        self._this_slot.append(destination)
        return destination not in self._received

    def __len__(self) -> int:
        return len(self._received)


def enrich_destinations(transactions: Iterable[Transaction]) -> list[Transaction]:
    """``transactions`` in time order, each with ``destination_first_seen`` set.
    The slot is the timestamp: transactions at the same instant do not see each
    other. The input order does not matter; the result is sorted by
    (timestamp, transaction_id), as the stores keep it."""
    memory = DestinationMemory()
    out = []
    for txn in sorted(transactions, key=lambda t: (t.timestamp, t.transaction_id)):
        first_seen = memory.observe(txn.timestamp, txn.counterparty)
        out.append(txn if first_seen == txn.destination_first_seen else
                   txn.model_copy(update={"destination_first_seen": first_seen}))
    return out
