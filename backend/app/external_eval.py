"""Evaluate the transaction rules on PaySim, an external synthetic mobile-money dataset.

PaySim (Lopez-Rojas et al.) simulates about 6.3 million mobile-money
transactions over 744 hours. It was not built for FinShield, so it tests the
rules on data they were not written around. Run from ``backend/``::

    python -m app.external_eval --split tuning      # tune: steps 1-400 only, writes nothing
    python -m app.external_eval --freeze-design     # the design is final: record its version id
    python -m app.external_eval --report            # held-out, once: writes evaluation/paysim.md
    python -m app.external_eval --render            # rewrite paysim.md from the saved numbers

``evaluate`` is a plain function: it reads rows, scores them in-process and
returns metrics. Only the command line writes files.

What is read, and what is not
-----------------------------
Only ``step``, ``type``, ``amount``, ``nameOrig``, ``nameDest`` and ``isFraud``
are read, the last as ground truth for the metrics and nothing else.
``nameDest`` is the payee: known when the money is sent, so a rule may read it.
It is only ever compared with the same customer's earlier payees. The balance columns
are never read: PaySim's documentation notes that transactions labelled fraud were
cancelled, so the balances give the label away. ``isFlaggedFraud`` (PaySim's
own rule) is never read either.

Mapping
-------
- ``step`` (one hour each) -> ``timestamp``: step 1 is 00:00 on day 1.
- ``nameOrig`` -> ``user_id``.
- ``type`` -> ``category``, see ``CATEGORY_FOR_TYPE``. Cash-in is money
  arriving, not spending, so it is not scored (labelled fraud there would count
  as missed; PaySim has none).
- ``amount`` -> ``amount``.
- ``type`` -> ``kind``: payment, transfer or cash-out. PaySim describes a debit as
  sending money out of the service to a bank account, so it counts as a cash-out
  (the report counts how often the account-drain rule fired on a debit, so the
  effect of that choice is visible).
- ``nameDest`` -> ``counterparty``.

Time split
----------
Steps 1-400 are the tuning set; steps 401 onward are held out.

- A tuning run stops reading at step 400, so it never loads a held-out row.
- A held-out run counts only steps 401 onward. Earlier rows build history (a bank
  judging a transaction knows the customer's earlier transactions; their labels
  are never kept). With ``history_from_step`` it ignores them instead: the
  command line runs both, the second as a lower bound.
- A held-out run needs ``frozen_version``, the registry version id recorded by
  ``--freeze-design`` after tuning, and refuses to start unless it matches the
  current registry: the design is fixed before held-out numbers are seen, and
  the report names the version they came from.

Rules that cannot be evaluated are reported as not applicable, never scored
as zero. They are left out of the registry for the transactions they cannot
apply to:

- For the whole dataset: rules that need data PaySim does not have (location),
  or finer timing than its hourly steps.
- Per transaction: rules that compare a customer with their own profile, when
  the customer has too few earlier transactions to build one.

Profiles use only the customer's transactions from earlier hours, never the
one being scored or anything after it.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence, Union

from .detection import assess, category_label
from .enrichment import DestinationMemory
from .models import Category, FraudFlag, Transaction, TransactionKind, UserProfile
from .registry_version import current_version
from .rules import REVIEW_THRESHOLD, RULES, SHADOW_RULES, RuleConfig
from .scoring import assessment_from_flags

Registry = Mapping[str, RuleConfig]

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PATH = BACKEND_DIR / "data" / "external" / "paysim.csv"
REPORT_PATH = BACKEND_DIR / "evaluation" / "paysim.md"
# Written by --freeze-design after tuning; a held-out run needs it to match.
FREEZE_PATH = BACKEND_DIR / "evaluation" / "paysim_design_freeze.json"

# The only columns read. Everything else in the file is never parsed.
COLUMNS = ("step", "type", "amount", "nameOrig", "nameDest", "isFraud")
# Never read: the balances give the label away (transactions labelled fraud were
# cancelled), and isFlaggedFraud is PaySim's own rule. Tests check that none of
# these is in COLUMNS, that scrambling them changes nothing, and that no other
# file in the application mentions them.
LEAKING_COLUMNS = ("oldbalanceOrg", "newbalanceOrig", "oldbalanceDest", "newbalanceDest", "isFlaggedFraud")

# The time split: steps 1 to LAST_TUNING_STEP tune; later steps are held out.
LAST_TUNING_STEP = 400
SPLITS: dict[str, tuple[int, Optional[int]]] = {
    "tuning": (1, LAST_TUNING_STEP),
    "held-out": (LAST_TUNING_STEP + 1, None),
    "all": (1, None),
}


class DesignNotFrozen(RuntimeError):
    """A held-out run was asked for without a matching design freeze."""

EPOCH = datetime(2025, 1, 1)
NOT_AVAILABLE = "Not available"

TYPE_LABELS: dict[str, str] = {
    "PAYMENT": "Payment",
    "TRANSFER": "Transfer",
    "CASH_OUT": "Cash out",
    "DEBIT": "Debit",
    "CASH_IN": "Cash in",
}

# FinShield's categories describe what money is spent on. A payment to a merchant
# is the nearest thing to retail spending. Transfers, cash-outs and debits move
# money out of the account rather than buy goods; cash advance is the only
# category for that. Cash-in is money arriving and is not scored.
CATEGORY_FOR_TYPE: dict[str, Optional[Category]] = {
    "PAYMENT": Category.RETAIL,
    "TRANSFER": Category.CASH_ADVANCE,
    "CASH_OUT": Category.CASH_ADVANCE,
    "DEBIT": Category.CASH_ADVANCE,
    "CASH_IN": None,
}

KIND_FOR_TYPE: dict[str, TransactionKind] = {
    "PAYMENT": TransactionKind.PAYMENT,
    "TRANSFER": TransactionKind.TRANSFER,
    "CASH_OUT": TransactionKind.CASH_OUT,
    "DEBIT": TransactionKind.CASH_OUT,
}

# An evaluation setting, not a rule parameter: the fewest earlier transactions a
# customer needs before the rules that compare them with their own profile apply.
MIN_PROFILE_HISTORY = 5

# Rules that read the customer's profile (average, spread, usual categories, usual hours).
PROFILE_RULES = ("amount_anomaly", "micro_amount", "unusual_hour", "category_mismatch", "new_category_burst")
# Rules that judge a customer against their own history and need enough of it.
HISTORY_RULES = ("account_drain",)

SWEEP_THRESHOLDS: tuple[float, ...] = (10, 15, 20, 25, 30, 35, 40, 45, 50)


# --- Reading -------------------------------------------------------------------------


@dataclass(frozen=True)
class PaySimRow:
    step: int
    type: str
    amount: float
    name_orig: str
    is_fraud: bool
    name_dest: str = ""  # The payee. Last, with a default, so rows built by position keep working.


def read_rows(
    path: Union[str, Path], sample: Optional[int] = None, last_step: Optional[int] = None
) -> Iterator[PaySimRow]:
    """The first ``sample`` rows (all when None), reading only ``COLUMNS``.
    The first rows rather than a random sample, so customers keep their history.
    With ``last_step``, reading stops at the first later row: the file is in step
    order, so nothing after it is ever loaded."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise ValueError(f"Not a PaySim file: missing columns {', '.join(missing)}.")
        i_step, i_type, i_amount, i_name, i_dest, i_fraud = (header.index(c) for c in COLUMNS)
        for n, record in enumerate(reader):
            if sample is not None and n >= sample:
                return
            step = int(record[i_step])
            if last_step is not None and step > last_step:
                return
            yield PaySimRow(
                step=step,
                type=record[i_type],
                amount=float(record[i_amount]),
                name_orig=record[i_name],
                name_dest=record[i_dest],
                is_fraud=record[i_fraud] == "1",
            )


def timestamp_for(step: int) -> datetime:
    return EPOCH + timedelta(hours=step - 1)


def to_transaction(
    row: PaySimRow, index: int, destination_first_seen: Optional[bool] = None
) -> tuple[Optional[Transaction], str]:
    """The FinShield transaction for a row, or None and the reason it is not scored.
    The label is kept out: ``is_fraud`` is always False on what the rules see."""
    if row.type not in CATEGORY_FOR_TYPE:
        return None, f"Unknown type ({row.type})"
    category = CATEGORY_FOR_TYPE[row.type]
    if category is None:
        return None, f"{TYPE_LABELS[row.type]}: money arriving, not spending"
    if row.amount <= 0:
        return None, "Zero amount"
    return Transaction(
        transaction_id=f"paysim_{index:07d}",
        user_id=row.name_orig,
        amount=row.amount,
        merchant=NOT_AVAILABLE,
        category=category,
        timestamp=timestamp_for(row.step),
        city=NOT_AVAILABLE,
        state=NOT_AVAILABLE,
        latitude=0.0,
        longitude=0.0,
        kind=KIND_FOR_TYPE[row.type],
        counterparty=row.name_dest,
        destination_first_seen=destination_first_seen,
    ), ""


# --- Profiles and applicability ------------------------------------------------------


def profile_from(user_id: str, prior: Sequence[Transaction], min_history: int = MIN_PROFILE_HISTORY) -> Optional[UserProfile]:
    """A profile built only from ``prior``, or None when there are too few.
    Callers pass only transactions from before the one being scored."""
    if len(prior) < max(1, min_history):
        return None
    amounts = [t.amount for t in prior]
    hours = [t.timestamp.hour for t in prior]
    return UserProfile(
        user_id=user_id,
        home_city=NOT_AVAILABLE,
        home_state=NOT_AVAILABLE,
        home_latitude=0.0,
        home_longitude=0.0,
        avg_amount=statistics.fmean(amounts),
        std_amount=statistics.pstdev(amounts),
        typical_categories=list(dict.fromkeys(t.category for t in prior)),
        active_hour_start=min(hours),
        active_hour_end=max(hours),
    )


def _placeholder_profile(user_id: str) -> UserProfile:
    """Passed when no profile exists. Every rule that reads a profile is left out
    of the registry in that case, so nothing here is ever scored."""
    return UserProfile(
        user_id=user_id, home_city=NOT_AVAILABLE, home_state=NOT_AVAILABLE, home_latitude=0.0,
        home_longitude=0.0, avg_amount=0.0, std_amount=0.0, typical_categories=[],
        active_hour_start=0, active_hour_end=23,
    )


def dataset_not_applicable(rules: Registry = RULES) -> dict[str, str]:
    """Rules PaySim cannot support at all, with the reason."""
    reasons: dict[str, str] = {}
    if "geographic_anomaly" in rules:
        reasons["geographic_anomaly"] = "PaySim has no location data."
    if "velocity" in rules:
        window = rules["velocity"].params["window_minutes"]
        if window < 60:
            reasons["velocity"] = (
                f"PaySim times transactions to the hour, so no earlier transaction can fall inside the "
                f"rule's {window:g}-minute window."
            )
    return reasons


def not_applicable(
    txn: Transaction, prior: Sequence[Transaction], profile: Optional[UserProfile], rules: Registry = RULES
) -> dict[str, str]:
    """Every rule that cannot score this transaction, with the reason."""
    reasons = dataset_not_applicable(rules)
    if profile is None:
        for name in PROFILE_RULES:
            if name in rules:
                reasons[name] = "Too few earlier transactions to build a profile."
    for name in HISTORY_RULES:
        if name in rules and len(prior) < rules[name].params["min_history"]:
            reasons[name] = "Too few earlier transactions to judge against."
    if "daily_spend_spike" in rules:
        p = rules["daily_spend_spike"].params
        window_start = txn.timestamp - timedelta(hours=p["window_hours"])
        days = (window_start - prior[0].timestamp).total_seconds() / 86_400 if prior else 0.0
        if days < p["min_baseline_days"]:
            reasons["daily_spend_spike"] = "Too few days of earlier history for a usual day."
    if "multi_day_spend" in rules:
        p = rules["multi_day_spend"].params
        window_start = txn.timestamp - timedelta(days=p["window_days"])
        days = (window_start - prior[0].timestamp).total_seconds() / 86_400 if prior else 0.0
        if days < p["min_baseline_days"]:
            reasons["multi_day_spend"] = "Too few days of earlier history for usual spending over several days."
    return reasons


def highest_possible_score(names: Iterable[str], rules: Registry = RULES) -> float:
    """The score if every rule in ``names`` fired at full severity, through the
    shared scoring (compound multiplier and caps included)."""
    flags = [FraudFlag(rule=n, severity=1.0, weight=rules[n].weight, detail="") for n in names]
    return assessment_from_flags("ceiling", flags, rules).risk_score


# --- Evaluation ------------------------------------------------------------------------


@dataclass(frozen=True)
class Metrics:
    threshold: float
    fraud: int
    legitimate: int
    true_positives: int
    false_positives: int

    @property
    def recall(self) -> float:
        return self.true_positives / self.fraud if self.fraud else 0.0

    @property
    def precision(self) -> float:
        flagged = self.true_positives + self.false_positives
        return self.true_positives / flagged if flagged else 0.0

    @property
    def false_positive_rate(self) -> float:
        return self.false_positives / self.legitimate if self.legitimate else 0.0


def _history_bucket(count: int, min_history: int) -> str:
    if count == 0:
        return "no earlier transactions"
    if count < min_history:
        return f"1 to {min_history - 1} earlier transactions"
    return f"{min_history} or more earlier transactions"


Source = Union[str, Path, Sequence[PaySimRow]]


def _rows_factory(source: Source, sample: Optional[int], last_step: Optional[int] = None) -> Callable[[], Iterable[PaySimRow]]:
    if isinstance(source, (str, Path)):
        return lambda: read_rows(source, sample, last_step)
    rows = [r for r in list(source)[: sample if sample is not None else None] if last_step is None or r.step <= last_step]
    return lambda: iter(rows)


def evaluate(
    source: Source = DEFAULT_PATH,
    *,
    sample: Optional[int] = None,
    min_history: int = MIN_PROFILE_HISTORY,
    thresholds: Sequence[float] = SWEEP_THRESHOLDS,
    rules: Registry = RULES,
    keep_scores: bool = False,
    split: str = "all",
    frozen_version: Optional[str] = None,
    history_from_step: int = 1,
    baseline_rules: Optional[Registry] = None,
) -> dict[str, Any]:
    """Score PaySim rows in step order and return metrics. Writes nothing.

    Before scoring, an enrichment step sets ``destination_first_seen`` on each
    transaction: whether any row in an earlier step (from ``history_from_step``)
    sent money to its destination. Rules read that field, never bank-wide state.

    With ``baseline_rules``, every row is also scored with that registry in the
    same pass (for shadow runs: the live rules), and the result gains
    ``"baseline"``: its metrics at the review threshold, and how many rows the two
    registries scored differently although no shadow-only rule fired (which must
    be 0).

    ``split`` is "tuning", "held-out" or "all" (see ``SPLITS``); only rows inside
    it are counted. Earlier rows from ``history_from_step`` onward build history.
    A held-out run refuses to start unless ``frozen_version`` is the live
    registry's (``RULES``) version id.

    Two passes: the first finds customers with more than one row, so the second
    keeps history only for them (most PaySim customers appear once).
    """
    first_step, last_step = SPLITS[split]
    version = current_version(rules)
    # The gate protects the live design, whatever registry is being compared
    # with it (a "before" run scores the registry without the new rule).
    live = current_version(RULES)
    frozen = frozen_version == live.version_id
    refusal = (
        f"The held-out set (steps after {LAST_TUNING_STEP}) needs a frozen design: the current registry is "
        f"{live.version_id}, and the freeze records {frozen_version or 'nothing'}. Finish tuning, then run "
        "--freeze-design."
    )
    if split == "held-out" and not frozen:
        raise DesignNotFrozen(refusal)
    rows = _rows_factory(source, sample, last_step)
    seen: set[str] = set()
    repeat: set[str] = set()
    for row in rows():
        # Any split that reaches a held-out row needs the freeze, "all" included.
        if row.step > LAST_TUNING_STEP and not frozen:
            raise DesignNotFrozen(refusal)
        (repeat if row.name_orig in seen else seen).add(row.name_orig)
    del seen

    thresholds = sorted(set(thresholds) | {REVIEW_THRESHOLD})
    history: dict[str, list[Transaction]] = {}
    tp = Counter[float]()
    fp = Counter[float]()
    applicable = Counter[str]()
    excluded = Counter[str]()
    fraud_by_type = Counter[str]()
    rules_on_caught = Counter[str]()
    rules_on_false_positives = Counter[str]()
    missed_patterns = Counter[tuple[str, str]]()
    fraud_with_profile = fraud_caught_with_profile = 0
    reachable = Counter[bool]()  # scored transactions whose applicable rules could reach the threshold at all
    fraud_reachable = 0
    ceilings: dict[frozenset[str], float] = {}
    fraud_rows: list[tuple[int, str, float, bool]] = []  # (step, type, amount, caught)
    scores: list[tuple[str, float]] = []
    total = fraud = legitimate = scored = 0
    prev_step = 0
    # Account drain: where it fired, and money-out labelled fraud it could not judge.
    drain_fired = Counter[bool]()
    drain_fired_on_debit = 0
    drain_money_out_fraud = drain_unjudged_fraud = drain_no_history_fraud = 0
    # Enrichment (bank-wide), and transfer-level counts for this registry and the baseline.
    destinations = DestinationMemory()
    transfer = Counter[str]()  # fraud, legitimate, caught, false_positive (+ "base_" twins)
    shadow_fired = Counter[str]()  # "<rule>:fraud" / "<rule>:legitimate"
    base_tp = base_fp = differs_without_shadow = 0

    for index, row in enumerate(rows()):
        if row.step < prev_step:
            raise ValueError("Rows must be in step order, so that a profile never sees a later transaction.")
        prev_step = row.step
        first_seen = destinations.observe(row.step, row.name_dest) if row.step >= history_from_step else None
        if row.step < first_step:
            # Before the split: history only (from history_from_step on). The label
            # is not kept, since to_transaction leaves is_fraud False, and nothing
            # here is counted.
            if row.step >= history_from_step and row.name_orig in repeat:
                early, _ = to_transaction(row, index, first_seen)
                if early is not None:
                    history.setdefault(row.name_orig, []).append(early)
            continue
        total += 1
        fraud += row.is_fraud
        if row.is_fraud:
            fraud_by_type[TYPE_LABELS.get(row.type, row.type)] += 1

        txn, reason = to_transaction(row, index, first_seen)
        if txn is None:
            excluded[reason] += 1
            if row.is_fraud:
                fraud_rows.append((row.step, row.type, row.amount, False))
                missed_patterns[(TYPE_LABELS.get(row.type, row.type), "not scored")] += 1
            continue

        scored += 1
        legitimate += not row.is_fraud
        earlier = history.get(row.name_orig, [])
        prior = [t for t in earlier if t.timestamp < txn.timestamp]  # Strictly earlier hours only.
        profile = profile_from(row.name_orig, prior, min_history)
        reasons = not_applicable(txn, prior, profile, rules)
        registry = {name: cfg for name, cfg in rules.items() if name not in reasons}
        applicable.update(registry.keys())
        key = frozenset(registry)
        if key not in ceilings:
            ceilings[key] = highest_possible_score(key, rules)
        can_reach = ceilings[key] >= REVIEW_THRESHOLD
        reachable[can_reach] += 1
        fraud_reachable += can_reach and row.is_fraud

        assessment = assess(txn, profile or _placeholder_profile(row.name_orig), prior, registry)
        score = assessment.risk_score
        for t in thresholds:
            if score >= t:
                (tp if row.is_fraud else fp)[t] += 1
        caught = score >= REVIEW_THRESHOLD
        labels = [rules[f.rule].label for f in assessment.flags]
        fired_shadow = [f.rule for f in assessment.flags if f.rule in SHADOW_RULES]
        for name in fired_shadow:
            shadow_fired[f"{name}:{'fraud' if row.is_fraud else 'legitimate'}"] += 1
        is_transfer = row.type == "TRANSFER"
        if is_transfer:
            transfer["fraud" if row.is_fraud else "legitimate"] += 1
            transfer["caught" if row.is_fraud else "false_positive"] += caught
            transfer["fraud_first_seen" if row.is_fraud else "legitimate_first_seen"] += txn.destination_first_seen is True
        if baseline_rules is not None:
            base_reasons = not_applicable(txn, prior, profile, baseline_rules)
            base_registry = {n: c for n, c in baseline_rules.items() if n not in base_reasons}
            base_score = assess(txn, profile or _placeholder_profile(row.name_orig), prior, base_registry).risk_score
            base_caught = base_score >= REVIEW_THRESHOLD
            base_tp += base_caught and row.is_fraud
            base_fp += base_caught and not row.is_fraud
            if is_transfer:
                transfer["base_caught" if row.is_fraud else "base_false_positive"] += base_caught
            differs_without_shadow += (not fired_shadow) and base_score != score
        if "account_drain" in rules and txn.kind != TransactionKind.PAYMENT and row.is_fraud:
            drain_money_out_fraud += 1
            drain_unjudged_fraud += "account_drain" in reasons
            drain_no_history_fraud += not prior
        if any(f.rule == "account_drain" for f in assessment.flags):
            drain_fired[row.is_fraud] += 1
            drain_fired_on_debit += row.type == "DEBIT"
        if row.is_fraud:
            fraud_rows.append((row.step, row.type, row.amount, caught))
            fraud_with_profile += profile is not None
            if caught:
                fraud_caught_with_profile += profile is not None
                rules_on_caught.update(labels)
            else:
                missed_patterns[(TYPE_LABELS[row.type], _history_bucket(len(prior), min_history))] += 1
        elif caught:
            rules_on_false_positives.update(labels)
        if keep_scores:
            scores.append((txn.transaction_id, score))
        if row.name_orig in repeat:
            history.setdefault(row.name_orig, []).append(txn)

    # Missed rows that sit in a labelled transfer and cash-out pair: the same amount in the same hour.
    pairs: dict[tuple[int, float], set[str]] = {}
    for step, kind, amount, _ in fraud_rows:
        pairs.setdefault((step, amount), set()).add(kind)
    missed = [(s, k, a) for s, k, a, caught in fraud_rows if not caught]
    missed_in_pair = sum(1 for s, k, a in missed if {"TRANSFER", "CASH_OUT"} <= pairs[(s, a)])

    sweep = [Metrics(t, fraud, legitimate, tp[t], fp[t]) for t in thresholds]
    current = next(m for m in sweep if m.threshold == REVIEW_THRESHOLD)
    dataset_na = dataset_not_applicable(rules)
    result: dict[str, Any] = {
        "rows": total,
        "split": split,
        "steps": (first_step, last_step),
        "history_from_step": history_from_step,
        "registry_version": version.version_id,
        "registry_label": version.label,
        "sample": sample,
        "account_drain": {
            "fired_on_fraud": drain_fired[True],
            "fired_on_legitimate": drain_fired[False],
            "fired_on_debit": drain_fired_on_debit,
            "money_out_fraud": drain_money_out_fraud,
            "fraud_without_enough_history": drain_unjudged_fraud,
            "fraud_with_no_history": drain_no_history_fraud,
        },
        "scored": scored,
        "excluded": dict(excluded),
        "fraud": fraud,
        "legitimate_scored": legitimate,
        "fraud_by_type": dict(fraud_by_type),
        "min_history": min_history,
        "customers_with_more_than_one_row": len(repeat),
        "fraud_with_profile": fraud_with_profile,
        "fraud_caught_with_profile": fraud_caught_with_profile,
        "scored_that_could_reach_threshold": reachable[True],
        "fraud_that_could_reach_threshold": fraud_reachable,
        "round_amount_ceiling": highest_possible_score(["round_amount"], rules) if "round_amount" in rules else 0.0,
        "threshold": REVIEW_THRESHOLD,
        "current": current,
        "sweep": sweep,
        "applicability": [
            {
                "rule": cfg.label,
                "not_applicable": dataset_na.get(name, ""),
                "applicable_to": applicable[name],
            }
            for name, cfg in rules.items()
        ],
        "rules_on_caught": [(label, n) for label, n in rules_on_caught.most_common()],
        "rules_on_false_positives": [(label, n) for label, n in rules_on_false_positives.most_common()],
        "missed": len(missed),
        "missed_patterns": [(f"{kind}, {bucket}", n) for (kind, bucket), n in missed_patterns.most_common()],
        "missed_in_transfer_cash_out_pair": missed_in_pair,
    }
    result["transfers"] = dict(transfer)
    result["shadow_rules_fired"] = dict(shadow_fired)
    result["destinations_known"] = len(destinations)
    if baseline_rules is not None:
        result["baseline"] = {
            "registry_version": current_version(baseline_rules).version_id,
            "current": Metrics(REVIEW_THRESHOLD, fraud, legitimate, base_tp, base_fp),
            "differs_without_shadow_rule": differs_without_shadow,
        }
    if keep_scores:
        result["scores"] = scores
    return result


# --- Peer baseline for new customers (tuning steps only) -------------------------------

# Where the frozen baseline is written; the shadow registry's value must match it.
PEER_BASELINE_PATH = BACKEND_DIR / "evaluation" / "paysim_peer_baseline.json"
PEER_PERCENTILES = (90, 95, 99)


def nearest_rank(sorted_values: Sequence[float], pct: float) -> float:
    """The nearest-rank percentile: the smallest value with at least ``pct``% of
    values at or below it. Always one of the values; nothing is interpolated."""
    if not sorted_values:
        raise ValueError("No values.")
    rank = max(1, math.ceil(pct / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def peer_transfer_percentiles(
    source: Source = DEFAULT_PATH,
    *,
    percentiles: Sequence[float] = PEER_PERCENTILES,
    max_history: int = 10,
    sample: Optional[int] = None,
) -> dict[str, Any]:
    """Transfer amounts by customers with fewer than ``max_history`` earlier
    transactions, at the given percentiles. Reads the tuning steps only (reading
    stops after step ``LAST_TUNING_STEP``) and never reads the fraud label.
    "Earlier transactions" are counted as the harness counts history: the
    customer's scored transactions in strictly earlier steps. Writes nothing."""
    rows = _rows_factory(source, sample, LAST_TUNING_STEP)
    seen: set[str] = set()
    repeat: set[str] = set()
    for row in rows():
        (repeat if row.name_orig in seen else seen).add(row.name_orig)
    del seen
    counts: Counter[str] = Counter()
    pending: list[str] = []
    current: Optional[int] = None
    amounts: list[float] = []
    for row in rows():
        if row.step > LAST_TUNING_STEP:
            raise ValueError("The peer baseline reads tuning steps only.")
        if row.step != current:
            counts.update(pending)  # a step's transactions count as history only after it ends
            pending, current = [], row.step
        if CATEGORY_FOR_TYPE.get(row.type) is None or row.amount <= 0:
            continue  # not a scored transaction
        if row.type == "TRANSFER" and counts.get(row.name_orig, 0) < max_history:
            amounts.append(row.amount)
        if row.name_orig in repeat:
            pending.append(row.name_orig)
    amounts.sort()
    return {
        "steps": [1, LAST_TUNING_STEP],
        "max_history": max_history,
        "transfers": len(amounts),
        "method": "nearest rank",
        "labels_read": False,
        "percentiles": {str(int(p) if float(p).is_integer() else p): nearest_rank(amounts, p) for p in percentiles},
    }


# --- Report ----------------------------------------------------------------------------


def _pct(x: float) -> str:
    return f"{x:.2%}"


def _share(n: float, d: float) -> str:
    return f"{n / d:.1%}" if d else "n/a"


def _detail_sections(result: dict[str, Any], h: str = "##") -> list[str]:
    """The per-run sections: sweep, why, missed patterns, rules, applicability, mapping."""
    fraud = result["fraud"]
    transfers_and_cash_outs = result["fraud_by_type"].get("Transfer", 0) + result["fraud_by_type"].get("Cash out", 0)
    no_history = sum(n for pattern, n in result["missed_patterns"] if "no earlier transactions" in pattern)
    top_pattern, top_count = result["missed_patterns"][0] if result["missed_patterns"] else ("none", 0)
    drain = result.get("account_drain", {})
    if drain.get("money_out_fraud"):
        drain_note = (
            f"FinShield's Account drain rule looks for this, but it judges a customer against their own history, and "
            f"{drain['fraud_without_enough_history']:,} of the {drain['money_out_fraud']:,} labelled transfers and "
            f"cash-outs scored here came from a customer with too little history for it to judge "
            f"({drain['fraud_with_no_history']:,} with no earlier transaction at all)."
        )
    else:
        drain_note = "The registry scored here has no rule for it: its rules compare each customer with their own spending history."
    return [
        f"{h} Threshold sweep",
        "| Threshold | Recall | Precision | False-positive rate | Caught | Legitimate flagged |\n|---:|---:|---:|---:|---:|---:|\n"
        + "\n".join(
            f"| {m.threshold:g}{' (current)' if m.threshold == result['threshold'] else ''} | {_pct(m.recall)} | "
            f"{_pct(m.precision)} | {_pct(m.false_positive_rate)} | {m.true_positives:,} | {m.false_positives:,} |"
            for m in result["sweep"]
        ),
        f"{h} Why the numbers look like this",
        f"- **The labelled fraud is account draining.** {_share(transfers_and_cash_outs, fraud)} of it is transfers "
        "and cash-outs. PaySim's documentation describes the pattern: control of a customer's account is taken, the "
        f"balance is transferred to another account, and that account cashes it out. {drain_note}",
        f"- **There is almost no history to compare with.** Only {result['customers_with_more_than_one_row']:,} "
        f"customers appear more than once. {_share(no_history, result['missed'])} of the missed fraud came from a "
        f"customer with no earlier transaction at all, and "
        + (
            f"only {result['fraud_with_profile']:,} labelled-fraud transactions had"
            if result["fraud_with_profile"]
            else "no labelled-fraud transaction had"
        )
        + f" the {result['min_history']} earlier transactions a profile needs. Without a profile the "
        "amount, category, hour, burst and account-drain rules cannot apply, and are reported below as not "
        "applicable rather than counted as quiet.",
        f"- **Most transactions could not reach the threshold whatever happened.** For "
        f"{result['scored'] - result['scored_that_could_reach_threshold']:,} of {result['scored']:,} scored "
        f"transactions, and {fraud - result['fraud_that_could_reach_threshold']:,} of {fraud:,} labelled-fraud ones, "
        f"the rules that could apply would score below {result['threshold']:g} even if every one fired at full "
        f"strength. Where round amount is the only one, the ceiling is {result['round_amount_ceiling']:g} points.",
        "- **Two rules cannot run on PaySim at all:** "
        + "; ".join(f"{a['rule'].lower()} ({a['not_applicable'].rstrip('.')})" for a in result["applicability"] if a["not_applicable"])
        + ".",
        f"- **Missed transactions that sit in a transfer and cash-out pair:** {result['missed_in_transfer_cash_out_pair']:,} "
        f"of {result['missed']:,} missed ({_share(result['missed_in_transfer_cash_out_pair'], result['missed'])}) have a "
        "labelled transfer and cash-out of the same amount in the same hour. That pairing is described here from the "
        "labels; no rule reads it, and in PaySim the two halves belong to different customers.",
        f"{h} Most common pattern among missed fraud",
        f"**{top_pattern}**: {top_count:,} of {result['missed']:,} missed ({_share(top_count, result['missed'])}).\n\n"
        "| Pattern | Missed |\n|---|---:|\n"
        + "\n".join(f"| {pattern} | {n:,} |" for pattern, n in result["missed_patterns"][:8]),
        f"{h} Rules that fired on caught fraud",
        (
            "| Rule | Caught transactions it fired on |\n|---|---:|\n"
            + "\n".join(f"| {label} | {n:,} |" for label, n in result["rules_on_caught"])
            if result["rules_on_caught"]
            else "No labelled-fraud transaction reached the threshold."
        ),
        (
            "On flagged legitimate transactions: "
            + ", ".join(f"{label} ({n:,})" for label, n in result["rules_on_false_positives"])
            + "."
            if result["rules_on_false_positives"]
            else "No legitimate transaction reached the threshold."
        ),
        f"{h} Which rules could apply",
        "| Rule | Applicable to |\n|---|---|\n"
        + "\n".join(
            f"| {a['rule']} | Not applicable: {a['not_applicable']} |"
            if a["not_applicable"]
            else f"| {a['rule']} | {a['applicable_to']:,} of {result['scored']:,} scored ({_share(a['applicable_to'], result['scored'])}) |"
            for a in result["applicability"]
        ),
    ]


def _mapping_section(min_history: int, excluded: Mapping[str, int], h: str = "##") -> list[str]:
    return [
        f"{h} How PaySim was mapped",
        "- Only the step, type, amount, origin account, destination account and label columns are read. The balance "
        "columns are never read: PaySim's documentation notes that transactions labelled fraud were cancelled, so "
        "balances give the label away. PaySim's own flag column is not read either. The label is used only to "
        "compute these metrics; rows used as history never carry it.\n"
        "- Each step is one hour; step 1 is midnight on day 1.\n"
        "- The origin account is the customer; the destination account is the payee, which is known when the money "
        "is sent and is only ever compared with the same customer's earlier payees.\n"
        "- Type to category: "
        + "; ".join(f"{TYPE_LABELS[t]} to {category_label(c) if c else 'not scored'}" for t, c in CATEGORY_FOR_TYPE.items())
        + ". Cash-in is money arriving, not spending.\n"
        "- Transfers are transfers; cash-outs and debits (money sent out of the service to a bank account) are "
        "cash-outs.\n"
        f"- Profiles (average, spread, usual categories and hours) use only the customer's transactions from "
        f"earlier hours, and need at least {min_history}. Transactions in the same hour are not counted "
        "as earlier, because PaySim does not order them within the hour.\n"
        "- Not scored: " + (", ".join(f"{reason} ({n:,})" for reason, n in excluded.items()) or "nothing")
        + ". Labelled fraud among them would count as missed.",
    ]


def markdown(result: dict[str, Any], source_note: str = "") -> str:
    """A report for one run (``--split``). The before-and-after report is ``comparison_markdown``."""
    cur: Metrics = result["current"]
    first, last = result["steps"]
    steps = f"steps {first} to {last}" if last else (f"steps {first} onward" if first > 1 else "every step")
    rows_note = f"the first {result['rows']:,} rows" if result["sample"] else f"{result['rows']:,} rows ({steps})"
    out = [
        "# FinShield transaction rules on PaySim",
        f"PaySim is a public synthetic mobile-money dataset. This run scored {rows_note}, "
        f"{result['scored']:,} of them after the exclusions below{source_note}, with registry "
        f"{result['registry_label']} (`{result['registry_version']}`).",
        "## Results at the current threshold",
        f"At the review threshold of {result['threshold']:g}:\n\n"
        f"| Measure | Value |\n|---|---:|\n"
        f"| Labelled fraud | {result['fraud']:,} |\n"
        f"| Caught (recall) | {cur.true_positives:,} ({_pct(cur.recall)}) |\n"
        f"| Flagged transactions that were labelled fraud (precision) | {_pct(cur.precision)} |\n"
        f"| Legitimate transactions flagged (false-positive rate) | {cur.false_positives:,} of {cur.legitimate:,} ({_pct(cur.false_positive_rate)}) |",
        *_detail_sections(result),
        *_mapping_section(result["min_history"], result["excluded"]),
    ]
    return "\n\n".join(out) + "\n"


# --- Freeze, held-out once, and the before-and-after report -----------------------------

RESULTS_PATH = BACKEND_DIR / "evaluation" / "paysim_results.json"
DRAIN = "account_drain"


def registry_without(name: str, rules: Registry = RULES) -> dict[str, RuleConfig]:
    return {n: cfg for n, cfg in rules.items() if n != name}


class FreezeError(RuntimeError):
    """A freeze or report was refused; the message says why."""


def read_freeze(path: Path = FREEZE_PATH) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def freeze_design(path: Path = FREEZE_PATH, today: Optional[date] = None) -> dict[str, Any]:
    """Record the live registry as the final design, before any held-out row is read.

    Refuses a registry with no changelog entry, and refuses to replace a freeze
    whose held-out run has started: a design changed after seeing held-out
    numbers cannot be tested honestly on the same held-out set.
    """
    live = current_version(RULES)
    if live.label == "unreleased":
        raise FreezeError(
            f"Registry {live.version_id} has no entry in rules_changelog.md. Add one before freezing, so the "
            "report can name the version its numbers came from."
        )
    existing = read_freeze(path)
    if existing and existing.get("held_out_run_on"):
        if existing["version_id"] == live.version_id:
            return existing
        raise FreezeError(
            f"The held-out set was already run for {existing['label']} ({existing['version_id']}) on "
            f"{existing['held_out_run_on']}. A design changed after that cannot be tested honestly on the same "
            "held-out set. If you accept that, delete the freeze file deliberately and say so in the report."
        )
    record = {
        "version_id": live.version_id,
        "label": live.label,
        "frozen_on": (today or date.today()).isoformat(),
        "last_tuning_step": LAST_TUNING_STEP,
        "held_out_run_on": None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def _jsonable(result: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in result.items() if k != "scores"}
    out["current"] = asdict(result["current"])
    out["sweep"] = [asdict(m) for m in result["sweep"]]
    out["steps"] = list(result["steps"])
    return out


def _restored(result: dict[str, Any]) -> dict[str, Any]:
    return {**result, "current": Metrics(**result["current"]), "sweep": [Metrics(**m) for m in result["sweep"]]}


def run_report(
    path: Union[str, Path] = DEFAULT_PATH,
    *,
    freeze_path: Path = FREEZE_PATH,
    experiment: Optional[Callable[[Union[str, Path]], dict[str, Any]]] = None,
    generated: Optional[Callable[[Registry], Any]] = None,
    today: Optional[date] = None,
) -> dict[str, Any]:
    """Every number in paysim.md, from one held-out run. Writes only the freeze file.

    The freeze is marked as used before the first held-out row is read, so a
    second report on the same design is refused even if this one fails part way.
    """
    freeze = read_freeze(freeze_path)
    if freeze is None:
        raise FreezeError("No design freeze. Finish tuning on steps 1 to 400, then run --freeze-design.")
    if freeze.get("held_out_run_on"):
        raise FreezeError(
            f"The held-out set was already run for {freeze['label']} on {freeze['held_out_run_on']}. "
            "To rewrite the report from the saved numbers, use --render."
        )
    live = current_version(RULES)
    if freeze["version_id"] != live.version_id:
        raise DesignNotFrozen(
            f"The freeze records {freeze['version_id']} but the current registry is {live.version_id}."
        )
    if generated is None:
        from .evaluate import evaluate as generated
    if experiment is None:
        from experiments.new_payee_signal import run as experiment  # Tuning set only; not part of the app.

    before = registry_without(DRAIN)
    runs = {
        "tuning_before": evaluate(path, split="tuning", rules=before),
        "tuning_after": evaluate(path, split="tuning"),
    }
    exp = experiment(path)

    run_on = (today or date.today()).isoformat()
    freeze_path.write_text(json.dumps({**freeze, "held_out_run_on": run_on}, indent=2) + "\n", encoding="utf-8")
    fv = freeze["version_id"]
    runs["held_out_before"] = evaluate(path, split="held-out", rules=before, frozen_version=fv)
    runs["held_out_after"] = evaluate(path, split="held-out", frozen_version=fv)
    runs["held_out_after_without_history"] = evaluate(
        path, split="held-out", frozen_version=fv, history_from_step=LAST_TUNING_STEP + 1
    )

    from .evaluate import read_baseline

    gen = {"before": asdict(generated(before)), "after": asdict(generated(RULES)), "baseline": read_baseline()}
    return {
        "freeze": {**freeze, "held_out_run_on": run_on},
        "runs": {name: _jsonable(r) for name, r in runs.items()},
        "generated": gen,
        "experiment": exp,
    }


def _metric_row(name: str, registry: str, r: dict[str, Any]) -> str:
    m: Metrics = r["current"]
    return (
        f"| {name} | {registry} | {m.fraud:,} | {m.true_positives:,} | {_pct(m.recall)} | {_pct(m.precision)} | "
        f"{m.false_positives:,} of {m.legitimate:,} | {_pct(m.false_positive_rate)} |"
    )


def _held_out_verdict(t: Metrics, h: Metrics) -> str:
    if t.true_positives == 0 and h.true_positives == 0:
        recall = (
            "Recall is 0% on both sets, so held-out has nothing to fall short of. That is not evidence that the rule "
            "works: it did not fire on fraud in either set."
        )
    elif t.recall > 0 and h.recall < t.recall / 2:
        recall = f"**Held-out results are much worse than tuning:** recall is {_pct(h.recall)} against {_pct(t.recall)}."
    elif h.recall >= t.recall:
        recall = f"Held-out recall ({_pct(h.recall)}) is no worse than tuning recall ({_pct(t.recall)})."
    else:
        recall = f"Held-out recall ({_pct(h.recall)}) is lower than tuning recall ({_pct(t.recall)}), but not by half."
    if h.false_positives and h.false_positive_rate > 2 * t.false_positive_rate:
        fp = (
            f"**The held-out false-positive rate is much worse:** {_pct(h.false_positive_rate)} against "
            f"{_pct(t.false_positive_rate)}."
        )
    else:
        fp = f"The false-positive rate is {_pct(h.false_positive_rate)} on held-out and {_pct(t.false_positive_rate)} on tuning."
    return f"{recall} {fp}"


def comparison_markdown(saved: dict[str, Any]) -> str:
    freeze, gen, exp = saved["freeze"], saved["generated"], saved["experiment"]
    runs = {name: _restored(r) for name, r in saved["runs"].items()}
    tb, ta = runs["tuning_before"], runs["tuning_after"]
    hb, ha, hn = runs["held_out_before"], runs["held_out_after"], runs["held_out_after_without_history"]
    before_label, after_label = tb["registry_label"], ta["registry_label"]

    drain_rows = []
    for name, r in (("Tuning", ta), ("Held-out", ha), ("Held-out, without earlier history", hn)):
        d = r["account_drain"]
        drain_rows.append(
            f"| {name} | {d['fired_on_fraud']:,} | {d['fired_on_legitimate']:,} | {d['fired_on_debit']:,} | "
            f"{d['money_out_fraud']:,} | {d['fraud_without_enough_history']:,} | {d['fraud_with_no_history']:,} |"
        )

    b, g_before, g_after = gen["baseline"], gen["before"], gen["after"]
    recall_not_worse = g_after["episodes_caught"] * b["episodes"] >= b["episodes_caught"] * g_after["episodes"]
    fp_not_worse = g_after["false_positives"] <= b["false_positives"]
    unchanged = g_after == g_before
    if unchanged and recall_not_worse and fp_not_worse:
        gen_verdict = (
            "Unchanged: Account drain only judges transfers and cash-outs, and the generated data has none. The CI "
            "baseline (`evaluation/baseline.json`) was not updated, because nothing it measures changed."
        )
    elif recall_not_worse and fp_not_worse:
        gen_verdict = (
            "Not worse than the baseline, but different from before the rule. The baseline is updated only by a "
            "deliberate `python -m app.evaluate --update-baseline`."
        )
    else:
        gen_verdict = "**Worse than the baseline.** The rule must not ship in this form."

    drain_t = ta["account_drain"]
    a, bb = exp["A"], exp["B"]
    per_catch = lambda o: f"{o['flagged_legitimate'] / o['flagged_fraud']:.0f}" if o["flagged_fraud"] else "n/a"  # noqa: E731

    out = [
        "# FinShield transaction rules on PaySim",
        "PaySim is a public synthetic mobile-money dataset (about 6.4 million transactions, one step per hour). "
        "FinShield was not built around it, so it tests the rules on data they were not written for. This report "
        "was produced by `python -m app.external_eval --report`, and the numbers are saved in "
        "`evaluation/paysim_results.json`.",
        "## How the data was split",
        f"- **Tuning set: steps 1 to {LAST_TUNING_STEP}** ({ta['rows']:,} rows). The Account drain rule was designed "
        f"and checked on these steps only. A tuning run stops reading the file after step {LAST_TUNING_STEP}.\n"
        f"- **Held-out set: steps {LAST_TUNING_STEP + 1} onward** ({ha['rows']:,} rows). It was run once, on "
        f"{freeze['held_out_run_on']}, after the design was frozen as {freeze['label']} (`{freeze['version_id']}`) on "
        f"{freeze['frozen_on']}. The code refuses to read a held-out row unless the live registry matches the "
        "freeze, and refuses a second report on the same freeze.\n"
        f"- **History:** when scoring the held-out set, a customer's earlier transactions (from step 1) count as "
        "history, as they would for a bank; their labels are never kept. A second held-out run ignores everything "
        f"before step {LAST_TUNING_STEP + 1}, as a lower bound.\n"
        "- **Columns:** only step, type, amount, origin, destination and the label are read. The balance columns "
        "and PaySim's own flag are never read: the balances give the label away, because transactions labelled fraud "
        "were cancelled.",
        f"## Before and after Account drain, at threshold {ta['threshold']:g}",
        f"Before is registry {before_label} (`{tb['registry_version']}`), without Account drain; after is "
        f"{after_label} (`{ta['registry_version']}`), with it.\n\n"
        "| Set | Registry | Labelled fraud | Caught | Recall | Precision | Legitimate flagged | False-positive rate |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|\n"
        + "\n".join([
            _metric_row("Tuning", before_label, tb),
            _metric_row("Tuning", after_label, ta),
            _metric_row("Held-out", before_label, hb),
            _metric_row("Held-out", after_label, ha),
            _metric_row("Held-out, without earlier history", after_label, hn),
        ])
        + "\n\nPrecision is shown as 0.00% when nothing was flagged.",
        "## Held-out compared with tuning",
        _held_out_verdict(ta["current"], ha["current"]),
        "## Where Account drain fired",
        "| Set | Fired on labelled fraud | Fired on legitimate | Of those, on debits | Labelled-fraud transfers and cash-outs | Too little history to judge | No earlier transaction at all |\n"
        "|---|---:|---:|---:|---:|---:|---:|\n"
        + "\n".join(drain_rows)
        + "\n\nDebits count as cash-outs (money sent out of the service). The debit column shows how often that "
        "choice mattered.",
        "## Generated data",
        "FinShield's own evaluation: five seeded synthetic datasets, episode recall and false positives at "
        f"threshold {b['threshold']:g}.\n\n"
        "| | Episodes caught | False positives |\n|---|---:|---:|\n"
        f"| CI baseline | {b['episodes_caught']} of {b['episodes']} | {b['false_positives']:,} of {b['legitimate']:,} |\n"
        f"| Before ({before_label}) | {g_before['episodes_caught']} of {g_before['episodes']} | {g_before['false_positives']:,} of {g_before['legitimate']:,} |\n"
        f"| After ({after_label}) | {g_after['episodes_caught']} of {g_after['episodes']} | {g_after['false_positives']:,} of {g_after['legitimate']:,} |\n\n"
        + gen_verdict,
        "## Cold-start blind spot",
        f"On the tuning set, {drain_t['fraud_with_no_history']:,} of {drain_t['money_out_fraud']:,} labelled-fraud "
        f"transfers and cash-outs ({_share(drain_t['fraud_with_no_history'], drain_t['money_out_fraud'])}) came from "
        f"an account with no earlier transaction at all, and {drain_t['fraud_without_enough_history']:,} "
        f"({_share(drain_t['fraud_without_enough_history'], drain_t['money_out_fraud'])}) from one with too little "
        "history for Account drain to judge. FinShield's rules judge each customer against that customer's own "
        "history, so they cannot judge these transactions at all. "
        + (
            "That is why Account drain does not change the numbers above: it never fired on either set, because "
            "on PaySim it almost never has anything to compare with."
            if not any(r["account_drain"]["fired_on_fraud"] + r["account_drain"]["fired_on_legitimate"] for r in (ta, ha))
            else "That is why Account drain changes the numbers above so little: on PaySim it rarely has anything "
            "to compare with."
        ),
        "### An experiment: a bank-wide new-payee signal",
        "`python -m experiments.new_payee_signal` measures a different kind of signal on the tuning set only: a "
        "transfer to an account that no one has sent money to in any earlier hour. It needs a memory of every "
        "account in the bank, not one customer's history. It is not in the rule registry or the scoring engine, "
        "and it changes no score.\n\n"
        "| Variant | Recall, all fraud | Recall, fraud transfers | Precision | False-positive rate, all | False-positive rate, transfers | Legitimate flagged per fraud caught |\n"
        "|---|---:|---:|---:|---:|---:|---:|\n"
        f"| A: new payee | {_pct(a['recall'])} | {_pct(a['recall_on_transfers'])} ({a['flagged_fraud']:,} of {a['fraud_transfers']:,}) | "
        f"{_pct(a['precision'])} | {_pct(a['false_positive_rate'])} | {_pct(a['false_positive_rate_on_transfers'])} "
        f"({a['flagged_legitimate']:,} of {a['legitimate_transfers']:,}) | {per_catch(a)} |\n"
        f"| B: new payee and above the usual transfer size | {_pct(bb['recall'])} | {_pct(bb['recall_on_transfers'])} "
        f"({bb['flagged_fraud']:,} of {bb['fraud_transfers']:,}) | {_pct(bb['precision'])} | "
        f"{_pct(bb['false_positive_rate'])} | {_pct(bb['false_positive_rate_on_transfers'])} "
        f"({bb['flagged_legitimate']:,} of {bb['legitimate_transfers']:,}) | {per_catch(bb)} |\n\n"
        "\"Usual transfer size\" is the median of all transfers in earlier hours. Recall on all fraud counts "
        "cash-outs too, which the signal does not look at.",
        "### Why it is not shipped",
        "- **It changes the architecture.** Every FinShield rule reads one customer's own history. This signal "
        "needs shared state about every account in the bank, updated as transactions arrive, so a score would "
        "depend on other customers' activity and on the order transactions are processed. The stores, replay, "
        "shadow mode and evaluation harness all assume the per-customer design.\n"
        f"- **It may be a simulator artifact.** In PaySim, {a['flagged_fraud']:,} of {a['fraud_transfers']:,} "
        "transfers labelled fraud go to an account that had never received money. That may be how the simulator "
        "generates fraud rather than how fraud behaves: real mule accounts are often older or reused, and nothing "
        "here shows that the signal would hold outside the simulator.\n"
        f"- **The false-positive cost is high.** Variant A flags {_pct(a['false_positive_rate_on_transfers'])} of "
        f"legitimate transfers, about {per_catch(a)} legitimate transfers for each fraud transfer it catches. "
        f"Variant B halves the false positives but also halves recall, and precision stays near "
        f"{_pct(bb['precision'])}.",
        "### What a real bank would use instead",
        "Signals about the account and the session, which PaySim does not have: how old the account is and "
        "whether it has completed identity checks (KYC); whether the transfer comes from a new device, a new "
        "location or a session that just reset a password or contact details; whether the payee's name matches "
        "the account (confirmation of payee); and the receiving account's age and any shared intelligence "
        "about mule accounts. These judge a customer with no history by what is known about the account, not "
        "by past spending.",
        f"## Details: held-out set, {after_label}",
        *_detail_sections(ha, "###"),
        *_mapping_section(ha["min_history"], ha["excluded"]),
        "## What this does and does not show",
        "PaySim tests the rules on data they were not designed around, which is its value. It is also synthetic, "
        "with a fraud pattern and a customer history shape unlike the card spending FinShield's rules model, so "
        "poor numbers here describe that mismatch, not performance on real fraud. Account drain was designed on "
        f"the tuning set (steps 1 to {LAST_TUNING_STEP}); no rule, weight or threshold was changed after the held-out "
        "results were seen.",
    ]
    return "\n\n".join(out) + "\n"


def _print_run(result: dict[str, Any]) -> None:
    cur = result["current"]
    print(
        f"{result['split']} ({result['registry_label']}): scored {result['scored']:,} of {result['rows']:,} rows. "
        f"At threshold {result['threshold']:g}: recall {_pct(cur.recall)}, precision {_pct(cur.precision)}, "
        f"false-positive rate {_pct(cur.false_positive_rate)}. Account drain: {result['account_drain']}"
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.external_eval", description="Evaluate the transaction rules on PaySim.")
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH, help="the PaySim CSV")
    parser.add_argument("--sample", type=int, default=None, help="score only the first N rows")
    parser.add_argument("--min-history", type=int, default=MIN_PROFILE_HISTORY, help="earlier transactions a profile needs")
    parser.add_argument("--output", type=Path, default=None, help=f"where to write the report (default for --report and --render: {REPORT_PATH.name}; a --split run writes only when given)")
    parser.add_argument("--freeze-path", type=Path, default=FREEZE_PATH)
    parser.add_argument("--results-path", type=Path, default=RESULTS_PATH)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--split", choices=sorted(SPLITS), help="score one split and write a report for it")
    mode.add_argument("--freeze-design", action="store_true", help="record the live registry as the final design")
    mode.add_argument("--report", action="store_true", help="the before-and-after report: runs the held-out set once")
    mode.add_argument("--render", action="store_true", help="rewrite the report from the saved numbers, scoring nothing")
    args = parser.parse_args(argv)

    try:
        if args.freeze_design:
            record = freeze_design(args.freeze_path)
            print(f"Design frozen: {record['label']} ({record['version_id']}) on {record['frozen_on']}. Wrote {args.freeze_path}")
            return 0
        if args.render:
            saved = json.loads(args.results_path.read_text(encoding="utf-8"))
        else:
            if not args.path.exists():
                parser.error(f"{args.path} does not exist. Download PaySim and place it there, or pass --path.")
            if args.report:
                saved = run_report(args.path, freeze_path=args.freeze_path)
                args.results_path.parent.mkdir(parents=True, exist_ok=True)
                args.results_path.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
                print(f"Wrote {args.results_path}")
            else:
                # A single run never passes the freeze: the held-out set is read only by --report, once.
                result = evaluate(args.path, sample=args.sample, min_history=args.min_history, split=args.split or "all")
                _print_run(result)
                if args.output:
                    args.output.parent.mkdir(parents=True, exist_ok=True)
                    args.output.write_text(markdown(result), encoding="utf-8")
                    print(f"Wrote {args.output}")
                return 0
    except (DesignNotFrozen, FreezeError) as exc:
        print(exc)
        return 1

    for name, r in saved["runs"].items():
        _print_run({**_restored(r), "split": name})
    output = args.output or REPORT_PATH
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(comparison_markdown(saved), encoding="utf-8")
    print(f"Wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
