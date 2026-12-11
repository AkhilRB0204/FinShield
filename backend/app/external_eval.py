"""Evaluate the transaction rules on PaySim, an external synthetic mobile-money dataset.

PaySim (Lopez-Rojas et al.) simulates about 6.3 million mobile-money
transactions over 744 hours. It was not built for FinShield, so it tests the
rules on data they were not written around. Run from ``backend/``::

    python -m app.external_eval --path data/external/paysim.csv [--sample N]

``evaluate`` is a plain function: it reads rows, scores them in-process and
returns metrics. Only the command line writes the report.

What is read, and what is not
-----------------------------
Only ``step``, ``type``, ``amount``, ``nameOrig`` and ``isFraud`` are read,
the last as ground truth for the metrics and nothing else. The balance columns
are never read: PaySim's documentation notes that fraudulent transactions were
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
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence, Union

from .detection import assess, category_label
from .models import Category, FraudFlag, Transaction, UserProfile
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig
from .scoring import assessment_from_flags

Registry = Mapping[str, RuleConfig]

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PATH = BACKEND_DIR / "data" / "external" / "paysim.csv"
REPORT_PATH = BACKEND_DIR / "evaluation" / "paysim.md"

# The only columns read. Everything else in the file is never parsed.
COLUMNS = ("step", "type", "amount", "nameOrig", "isFraud")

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

# An evaluation setting, not a rule parameter: the fewest earlier transactions a
# customer needs before the rules that compare them with their own profile apply.
MIN_PROFILE_HISTORY = 5

# Rules that read the customer's profile (average, spread, usual categories, usual hours).
PROFILE_RULES = ("amount_anomaly", "micro_amount", "unusual_hour", "category_mismatch", "new_category_burst")

SWEEP_THRESHOLDS: tuple[float, ...] = (10, 15, 20, 25, 30, 35, 40, 45, 50)


# --- Reading -------------------------------------------------------------------------


@dataclass(frozen=True)
class PaySimRow:
    step: int
    type: str
    amount: float
    name_orig: str
    is_fraud: bool


def read_rows(path: Union[str, Path], sample: Optional[int] = None) -> Iterator[PaySimRow]:
    """The first ``sample`` rows (all when None), reading only ``COLUMNS``.
    The first rows rather than a random sample, so customers keep their history."""
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise ValueError(f"Not a PaySim file: missing columns {', '.join(missing)}.")
        i_step, i_type, i_amount, i_name, i_fraud = (header.index(c) for c in COLUMNS)
        for n, record in enumerate(reader):
            if sample is not None and n >= sample:
                return
            yield PaySimRow(
                step=int(record[i_step]),
                type=record[i_type],
                amount=float(record[i_amount]),
                name_orig=record[i_name],
                is_fraud=record[i_fraud] == "1",
            )


def timestamp_for(step: int) -> datetime:
    return EPOCH + timedelta(hours=step - 1)


def to_transaction(row: PaySimRow, index: int) -> tuple[Optional[Transaction], str]:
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
    if "daily_spend_spike" in rules:
        p = rules["daily_spend_spike"].params
        window_start = txn.timestamp - timedelta(hours=p["window_hours"])
        days = (window_start - prior[0].timestamp).total_seconds() / 86_400 if prior else 0.0
        if days < p["min_baseline_days"]:
            reasons["daily_spend_spike"] = "Too few days of earlier history for a usual day."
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


def _rows_factory(source: Source, sample: Optional[int]) -> Callable[[], Iterable[PaySimRow]]:
    if isinstance(source, (str, Path)):
        return lambda: read_rows(source, sample)
    rows = list(source)[: sample if sample is not None else None]
    return lambda: iter(rows)


def evaluate(
    source: Source = DEFAULT_PATH,
    *,
    sample: Optional[int] = None,
    min_history: int = MIN_PROFILE_HISTORY,
    thresholds: Sequence[float] = SWEEP_THRESHOLDS,
    rules: Registry = RULES,
    keep_scores: bool = False,
) -> dict[str, Any]:
    """Score PaySim rows in step order and return metrics. Writes nothing.

    Two passes: the first finds customers with more than one row, so the second
    keeps history only for them (most PaySim customers appear once).
    """
    rows = _rows_factory(source, sample)
    seen: set[str] = set()
    repeat: set[str] = set()
    for row in rows():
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
    last_step = 0

    for index, row in enumerate(rows()):
        if row.step < last_step:
            raise ValueError("Rows must be in step order, so that a profile never sees a later transaction.")
        last_step = row.step
        total += 1
        fraud += row.is_fraud
        if row.is_fraud:
            fraud_by_type[TYPE_LABELS.get(row.type, row.type)] += 1

        txn, reason = to_transaction(row, index)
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
        "sample": sample,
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
    if keep_scores:
        result["scores"] = scores
    return result


# --- Report ----------------------------------------------------------------------------


def _pct(x: float) -> str:
    return f"{x:.2%}"


def markdown(result: dict[str, Any], source_note: str = "") -> str:
    cur: Metrics = result["current"]
    fraud = result["fraud"]
    rows_note = f"the first {result['rows']:,} rows" if result["sample"] else f"all {result['rows']:,} rows"
    transfers_and_cash_outs = result["fraud_by_type"].get("Transfer", 0) + result["fraud_by_type"].get("Cash out", 0)
    no_history = sum(n for pattern, n in result["missed_patterns"] if "no earlier transactions" in pattern)
    top_pattern, top_count = result["missed_patterns"][0] if result["missed_patterns"] else ("none", 0)
    share = lambda n, d: f"{n / d:.1%}" if d else "n/a"  # noqa: E731

    out = [
        "# FinShield transaction rules on PaySim",
        f"PaySim is a public synthetic mobile-money dataset. This evaluation scored {rows_note} "
        f"({result['scored']:,} scored after the exclusions below){source_note}. It was run with "
        "`python -m app.external_eval`; nothing was tuned on it.",
        "## Results at the current threshold",
        f"At the review threshold of {result['threshold']:g}:\n\n"
        f"| Measure | Value |\n|---|---:|\n"
        f"| Labelled fraud | {fraud:,} |\n"
        f"| Caught (recall) | {cur.true_positives:,} ({_pct(cur.recall)}) |\n"
        f"| Flagged transactions that were labelled fraud (precision) | {_pct(cur.precision)} |\n"
        f"| Legitimate transactions flagged (false-positive rate) | {cur.false_positives:,} of {cur.legitimate:,} ({_pct(cur.false_positive_rate)}) |",
        "## Threshold sweep",
        "| Threshold | Recall | Precision | False-positive rate | Caught | Legitimate flagged |\n|---:|---:|---:|---:|---:|---:|\n"
        + "\n".join(
            f"| {m.threshold:g}{' (current)' if m.threshold == result['threshold'] else ''} | {_pct(m.recall)} | "
            f"{_pct(m.precision)} | {_pct(m.false_positive_rate)} | {m.true_positives:,} | {m.false_positives:,} |"
            for m in result["sweep"]
        ),
        "## Why the numbers look like this",
        f"- **The labelled fraud is account draining that FinShield has no rule for.** "
        f"{share(transfers_and_cash_outs, fraud)} of it is transfers and cash-outs. PaySim's documentation describes "
        "the pattern: control of a customer's account is taken, the balance is transferred to another account, and "
        "that account cashes it out. FinShield has no rule for an account emptied by a transfer followed by a "
        "cash-out; its rules compare each customer with their own spending history.",
        f"- **There is almost no history to compare with.** Only {result['customers_with_more_than_one_row']:,} "
        f"customers appear more than once. {share(no_history, result['missed'])} of the missed fraud came from a "
        f"customer with no earlier transaction at all, and "
        + (
            f"only {result['fraud_with_profile']:,} labelled-fraud transactions had"
            if result["fraud_with_profile"]
            else "no labelled-fraud transaction had"
        )
        + f" the {result['min_history']} earlier transactions a profile needs. Without a profile the "
        "amount, category, hour and burst rules cannot apply, and are reported below as not applicable rather "
        "than counted as quiet.",
        f"- **Most transactions could not reach the threshold whatever happened.** For "
        f"{result['scored'] - result['scored_that_could_reach_threshold']:,} of {result['scored']:,} scored "
        f"transactions, and {fraud - result['fraud_that_could_reach_threshold']:,} of {fraud:,} labelled-fraud ones, "
        f"the rules that could apply would score below {result['threshold']:g} even if every one fired at full "
        f"strength. Where round amount is the only one, the ceiling is {result['round_amount_ceiling']:g} points.",
        f"- **Two rules cannot run on PaySim at all:** "
        + "; ".join(f"{a['rule'].lower()} ({a['not_applicable'].rstrip('.')})" for a in result["applicability"] if a["not_applicable"])
        + ".",
        f"- **Missed transactions that sit in a transfer and cash-out pair:** {result['missed_in_transfer_cash_out_pair']:,} "
        f"of {result['missed']:,} missed ({share(result['missed_in_transfer_cash_out_pair'], result['missed'])}) have a "
        "labelled transfer and cash-out of the same amount in the same hour. That pairing is described here from the "
        "labels; no rule reads it.",
        "## Most common pattern among missed fraud",
        f"**{top_pattern}**: {top_count:,} of {result['missed']:,} missed ({share(top_count, result['missed'])}).\n\n"
        "| Pattern | Missed |\n|---|---:|\n"
        + "\n".join(f"| {pattern} | {n:,} |" for pattern, n in result["missed_patterns"][:8]),
        "## Rules that fired on caught fraud",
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
        "## Which rules could apply",
        "| Rule | Applicable to |\n|---|---|\n"
        + "\n".join(
            f"| {a['rule']} | Not applicable: {a['not_applicable']} |"
            if a["not_applicable"]
            else f"| {a['rule']} | {a['applicable_to']:,} of {result['scored']:,} scored ({share(a['applicable_to'], result['scored'])}) |"
            for a in result["applicability"]
        ),
        "## How PaySim was mapped",
        "- Only the step, type, amount, origin account and label columns are read. The balance columns are never "
        "read: PaySim's documentation notes that fraudulent transactions were cancelled, so balances give the label "
        "away. PaySim's own flag column is not read either. The label is used only to compute these metrics.\n"
        "- Each step is one hour; step 1 is midnight on day 1.\n"
        "- The origin account is the customer.\n"
        "- Type to category: "
        + "; ".join(
            f"{TYPE_LABELS[t]} to {category_label(c) if c else 'not scored'}" for t, c in CATEGORY_FOR_TYPE.items()
        )
        + ". Cash-in is money arriving, not spending.\n"
        f"- Profiles (average, spread, usual categories and hours) use only the customer's transactions from "
        f"earlier hours, and need at least {result['min_history']}. Transactions in the same hour are not counted "
        "as earlier, because PaySim does not order them within the hour.\n"
        "- Not scored: " + (", ".join(f"{reason} ({n:,})" for reason, n in result["excluded"].items()) or "nothing")
        + ". Labelled fraud among them would count as missed.",
        "## What this does and does not show",
        "PaySim tests the rules on data they were not designed around, which is its value. It is also synthetic, "
        "with a fraud pattern and a customer history shape unlike the card spending FinShield's rules model, so poor "
        "numbers here describe that mismatch, not performance on real fraud. No rule, weight or threshold was "
        "changed in response to these results.",
    ]
    return "\n\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.external_eval", description="Evaluate the transaction rules on PaySim.")
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH, help="the PaySim CSV")
    parser.add_argument("--sample", type=int, default=None, help="score only the first N rows")
    parser.add_argument("--min-history", type=int, default=MIN_PROFILE_HISTORY, help="earlier transactions a profile needs")
    parser.add_argument("--output", type=Path, default=REPORT_PATH)
    args = parser.parse_args(argv)
    if not args.path.exists():
        parser.error(f"{args.path} does not exist. Download PaySim and place it there, or pass --path.")

    result = evaluate(args.path, sample=args.sample, min_history=args.min_history)
    report = markdown(result)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")
    cur = result["current"]
    print(
        f"Scored {result['scored']:,} of {result['rows']:,} rows. At threshold {result['threshold']:g}: "
        f"recall {_pct(cur.recall)}, precision {_pct(cur.precision)}, false-positive rate {_pct(cur.false_positive_rate)}."
    )
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
