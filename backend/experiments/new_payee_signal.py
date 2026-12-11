"""Experiment, not a rule: how well would a bank-wide new-payee signal separate
PaySim's labelled fraud on the TUNING set (steps 1-400)?

Run from ``backend/``::

    python -m experiments.new_payee_signal [--path data/external/paysim.csv]

Nothing here is in the rule registry or the scoring engine, and nothing here
changes a score. It exists to put measured numbers behind the "Cold-start blind
spot" section of ``evaluation/paysim.md``.

The signal: a transfer whose destination has never received money from anyone
in an earlier step. FinShield's rules see one customer's own history; this needs
a bank-wide memory of every account that has received money, which is why it is
measured here rather than built.

Two variants, both on transfers:

- **A**: new payee alone.
- **B**: new payee and an amount above the median transfer of all earlier steps:
  sized against earlier data, not a fixed dollar amount, for customers with no
  history of their own.

"Earlier" means a strictly earlier step: PaySim does not order transactions
within an hour. Rows are read through ``external_eval.read_rows`` with
``last_step=400``, so only the whitelisted columns are read (never the balances
or ``isFlaggedFraud``) and no held-out row is loaded. The label is used only to
count.
"""

from __future__ import annotations

import argparse
import heapq
import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence, Union

from app.external_eval import CATEGORY_FOR_TYPE, DEFAULT_PATH, LAST_TUNING_STEP, PaySimRow, read_rows


class RunningMedian:
    """The exact median of everything added so far (two heaps)."""

    def __init__(self) -> None:
        self._low: list[float] = []  # max-heap, negated
        self._high: list[float] = []

    def add(self, x: float) -> None:
        if self._low and x > -self._low[0]:
            heapq.heappush(self._high, x)
        else:
            heapq.heappush(self._low, -x)
        if len(self._low) > len(self._high) + 1:
            heapq.heappush(self._high, -heapq.heappop(self._low))
        elif len(self._high) > len(self._low):
            heapq.heappush(self._low, -heapq.heappop(self._high))

    def median(self) -> Optional[float]:
        if not self._low:
            return None
        if len(self._low) > len(self._high):
            return -self._low[0]
        return (-self._low[0] + self._high[0]) / 2


@dataclass(frozen=True)
class Outcome:
    flagged_fraud: int
    flagged_legitimate: int
    fraud: int  # all labelled fraud among scored transactions (transfers and cash-outs)
    fraud_transfers: int
    legitimate: int  # all legitimate scored transactions
    legitimate_transfers: int

    @property
    def recall(self) -> float:
        return self.flagged_fraud / self.fraud if self.fraud else 0.0

    @property
    def recall_on_transfers(self) -> float:
        return self.flagged_fraud / self.fraud_transfers if self.fraud_transfers else 0.0

    @property
    def precision(self) -> float:
        flagged = self.flagged_fraud + self.flagged_legitimate
        return self.flagged_fraud / flagged if flagged else 0.0

    @property
    def false_positive_rate(self) -> float:
        return self.flagged_legitimate / self.legitimate if self.legitimate else 0.0

    @property
    def false_positive_rate_on_transfers(self) -> float:
        return self.flagged_legitimate / self.legitimate_transfers if self.legitimate_transfers else 0.0


def measure(rows: Iterable[PaySimRow]) -> dict[str, Outcome]:
    """Both variants over ``rows``, which must be in step order. Writes nothing."""
    received: set[str] = set()  # accounts that received money in an earlier step
    this_step: list[str] = []
    median = RunningMedian()
    step_amounts: list[float] = []
    current = 0
    flagged = {"A": Counter[bool](), "B": Counter[bool]()}
    fraud = fraud_transfers = legitimate = legitimate_transfers = 0

    for row in rows:
        if row.step != current:
            # Earlier steps become known only once their hour is over.
            received.update(this_step)
            for a in step_amounts:
                median.add(a)
            this_step, step_amounts, current = [], [], row.step
        this_step.append(row.name_dest)
        scored = CATEGORY_FOR_TYPE.get(row.type) is not None and row.amount > 0
        if scored:
            fraud += row.is_fraud
            legitimate += not row.is_fraud
        if row.type != "TRANSFER":
            continue
        fraud_transfers += row.is_fraud
        legitimate_transfers += not row.is_fraud
        typical = median.median()
        step_amounts.append(row.amount)
        new_payee = row.name_dest not in received
        if new_payee:
            flagged["A"][row.is_fraud] += 1
            if typical is not None and row.amount > typical:
                flagged["B"][row.is_fraud] += 1

    return {
        name: Outcome(c[True], c[False], fraud, fraud_transfers, legitimate, legitimate_transfers)
        for name, c in flagged.items()
    }


def report(outcomes: dict[str, Outcome]) -> dict[str, dict[str, float]]:
    return {
        name: {
            **asdict(o),
            "recall": o.recall,
            "recall_on_transfers": o.recall_on_transfers,
            "precision": o.precision,
            "false_positive_rate": o.false_positive_rate,
            "false_positive_rate_on_transfers": o.false_positive_rate_on_transfers,
        }
        for name, o in outcomes.items()
    }


def run(path: Union[str, Path] = DEFAULT_PATH) -> dict[str, dict[str, float]]:
    """The tuning set only: reading stops after step LAST_TUNING_STEP."""
    return report(measure(read_rows(path, last_step=LAST_TUNING_STEP)))


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m experiments.new_payee_signal", description=__doc__.splitlines()[0])
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.path), indent=2))


if __name__ == "__main__":
    main()
