"""Deterministic rule-based risk scoring.

Each rule takes the transaction, the user's profile, and the user's prior
transactions, reads its weight and thresholds from the rule registry, and
returns a ``FraudFlag`` or ``None``. No numbers are defined here; see
``rules.py``.

Flag details are complete sentences quoting the actual figures, because the
explanation layer repeats them verbatim. They must never contain snake_case
identifiers or state that a transaction is fraud.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Callable, Iterable, Mapping, Optional

from .generator import haversine_miles
from .models import (
    HIGH_RISK_CATEGORIES,
    Category,
    ExplanationSubject,
    FraudFlag,
    RiskAssessment,
    RiskLevel,
    Transaction,
    TransactionKind,
    UserProfile,
)
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig
from .scoring import assessment_from_flags, compound_multiplier  # noqa: F401 (re-exported)
from .scoring import flag as _flag
from .untrusted_text import quoted

Registry = Mapping[str, RuleConfig]
Rule = Callable[[Transaction, UserProfile, list[Transaction], Registry], Optional[FraudFlag]]


def _money(amount: float) -> str:
    return f"${amount:,.2f}"


def category_label(category: Category) -> str:
    """Human label for a category. Category values are snake_case and are never
    shown to users."""
    return category.value.replace("_", " ").capitalize()


def _z_score(txn: Transaction, profile: UserProfile) -> Optional[float]:
    if profile.std_amount <= 0:
        return None
    return (txn.amount - profile.avg_amount) / profile.std_amount


def _on_curve(points: list[list[float]], x: float) -> float:
    """Severity at ``x`` on a registry curve of [x, severity] points: linear
    between points, flat before the first and after the last."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def _days(value: float) -> str:
    """A day count for display, without a trailing ".0"."""
    return f"{round(value, 1):g}"


# --- Explanation subject -------------------------------------------------------

TRANSACTION_ACTIONS: dict[RiskLevel, str] = {
    RiskLevel.LOW: "No action is needed; this transaction can proceed normally.",
    RiskLevel.MEDIUM: "Keep watching this account for further unusual activity.",
    RiskLevel.HIGH: "Hold this transaction for manual review before it is approved.",
    RiskLevel.CRITICAL: (
        "Hold this transaction and contact the cardholder to confirm it before it settles."
    ),
}


def transaction_subject(txn: Transaction, review_threshold: float = REVIEW_THRESHOLD) -> ExplanationSubject:
    """How the explainer describes a transaction. Deliberately excludes
    ``is_fraud``: it is evaluation ground truth and never reaches the model."""
    return ExplanationSubject(
        noun="transaction",
        facts=[
            ("Amount", _money(txn.amount)),
            ("Merchant", txn.merchant),
            ("Category", category_label(txn.category)),
            ("Location", f"{txn.city}, {txn.state}"),
            ("Date and time", f"{txn.timestamp:%A %d %B %Y at %H:%M}"),
        ],
        # The merchant name is submitted text, so it is quoted: a name that reads
        # like an instruction is shown as a name, not as FinShield's words.
        summary=f"This transaction of {_money(txn.amount)} at {quoted(txn.merchant)}",
        review_threshold=review_threshold,
        actions=TRANSACTION_ACTIONS,
    )


# --- Rules ---------------------------------------------------------------------


def rule_amount_anomaly(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["amount_anomaly"]
    p = cfg.params
    z = _z_score(txn, profile)
    above_average = z is not None and z >= p["z_threshold"]

    largest = max(t.amount for t in prior) if len(prior) >= p["min_history"] else None
    multiple = txn.amount / largest if largest else None
    beyond_largest = multiple is not None and multiple >= p["max_multiple"]
    if not above_average and not beyond_largest:
        return None

    sentences = []
    if above_average:
        sentences.append(
            f"The amount of {_money(txn.amount)} is {z:.2f} standard deviations above this customer's "
            f"average of {_money(profile.avg_amount)} (standard deviation {_money(profile.std_amount)}), "
            f"at or above the threshold of {p['z_threshold']:g}."
        )
    if beyond_largest:
        sentences.append(
            f"{'It' if above_average else f'The amount of {_money(txn.amount)}'} is {multiple:.1f} times "
            f"the largest amount this customer has spent before ({_money(largest)}), at or above "
            f"{p['max_multiple']:g} times."
        )
    severity = 1.0 if beyond_largest else _on_curve(p["severity_curve"], z)
    return _flag("amount_anomaly", cfg, severity, " ".join(sentences))


def rule_micro_amount(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    # Card-testing signal. Requires both a small absolute amount and a small amount
    # relative to this user; either condition alone produces false positives.
    cfg = rules["micro_amount"]
    p = cfg.params
    z = _z_score(txn, profile)
    if z is None or not (txn.amount < p["ceiling"] and z <= p["max_z"]):
        return None
    return _flag(
        "micro_amount",
        cfg,
        p["severity"],
        f"The amount of {_money(txn.amount)} is below {_money(p['ceiling'])} and {abs(z):.2f} standard "
        f"deviations below this customer's average of {_money(profile.avg_amount)}, which is consistent "
        f"with card-testing patterns.",
    )


def rule_velocity(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["velocity"]
    p = cfg.params
    window_start = txn.timestamp - timedelta(minutes=p["window_minutes"])
    count = sum(1 for t in prior if t.timestamp >= window_start)
    if count < p["threshold"]:
        return None
    severity = min(1.0, p["base_severity"] + p["severity_step"] * (count - p["threshold"]))
    noun = "transaction" if count == 1 else "transactions"
    return _flag(
        "velocity",
        cfg,
        severity,
        f"{count} earlier {noun} occurred within the {p['window_minutes']:g} minutes before this one, "
        f"at or above the threshold of {p['threshold']:g}.",
    )


def rule_unusual_hour(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["unusual_hour"]
    p = cfg.params
    hour = txn.timestamp.hour
    start, end = profile.active_hour_start, profile.active_hour_end
    in_window = start <= hour <= end if start <= end else (hour >= start or hour <= end)
    if in_window:
        return None
    late_night = p["late_night_start"] <= hour <= p["late_night_end"]
    severity = p["late_night_severity"] if late_night else p["base_severity"]
    detail = (
        f"The transaction occurred at {txn.timestamp:%H:%M}, outside this customer's usual activity "
        f"window of {start:02d}:00 to {end:02d}:59."
    )
    if late_night:
        detail += (
            f" Activity between {p['late_night_start']:02d}:00 and {p['late_night_end']:02d}:59 "
            f"carries added severity."
        )
    return _flag("unusual_hour", cfg, severity, detail)


def rule_category_mismatch(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["category_mismatch"]
    p = cfg.params
    if txn.category in profile.typical_categories:
        return None
    high_risk = txn.category in HIGH_RISK_CATEGORIES
    usual = ", ".join(category_label(c) for c in profile.typical_categories)
    detail = (
        f"The category {category_label(txn.category)} is not among this customer's usual categories "
        f"({usual})."
    )
    if high_risk:
        detail += f" {category_label(txn.category)} is a high-risk category."
    return _flag(
        "category_mismatch",
        cfg,
        p["high_risk_severity"] if high_risk else p["standard_severity"],
        detail,
    )


def rule_geographic_anomaly(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["geographic_anomaly"]
    p = cfg.params
    distance = haversine_miles(profile.home_latitude, profile.home_longitude, txn.latitude, txn.longitude)
    if distance < p["min_distance_miles"]:
        return None
    detail = (
        f"This transaction in {txn.city}, {txn.state} is {distance:,.0f} miles from the customer's home "
        f"in {profile.home_city}, {profile.home_state}."
    )

    # Fastest implied travel from any prior transaction inside the lookback window.
    lookback_start = txn.timestamp - timedelta(hours=p["travel_lookback_hours"])
    fastest: Optional[tuple[float, float, float, Transaction]] = None
    for t in prior:
        if t.timestamp < lookback_start:
            continue
        hours = (txn.timestamp - t.timestamp).total_seconds() / 3600
        leg = haversine_miles(t.latitude, t.longitude, txn.latitude, txn.longitude)
        mph = leg / hours if hours > 0 else float("inf")
        if fastest is None or mph > fastest[0]:
            fastest = (mph, leg, hours, t)

    impossible = fastest is not None and fastest[0] > p["max_travel_mph"]
    if not impossible:
        # A recent travel purchase makes being away from home expected.
        grace_start = txn.timestamp - timedelta(days=p["travel_grace_days"])
        travel = set(p["travel_categories"])
        if any(t.timestamp >= grace_start and t.category.value in travel for t in prior):
            return None

    if impossible:
        mph, leg, hours, t = fastest
        return _flag(
            "geographic_anomaly",
            cfg,
            p["impossible_travel_severity"],
            detail
            + f" A transaction in {t.city}, {t.state} {hours:.2f} hours earlier is {leg:,.0f} miles away, "
            f"implying travel at {mph:,.0f} mph, above the maximum plausible speed of "
            f"{p['max_travel_mph']:,.0f} mph.",
        )

    severity = min(
        p["distance_severity_cap"],
        p["base_severity"] + (distance - p["min_distance_miles"]) / p["distance_ramp_miles"],
    )
    return _flag("geographic_anomaly", cfg, severity, detail)


def rule_round_amount(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["round_amount"]
    p = cfg.params
    if txn.amount < p["min_amount"] or not txn.amount.is_integer():
        return None
    if txn.category.value in p["exempt_categories"]:
        return None
    dollars = int(txn.amount)
    for multiple, severity in p["tiers"]:
        if dollars % multiple == 0:
            return _flag(
                "round_amount",
                cfg,
                severity,
                f"The amount of {_money(txn.amount)} is an exact multiple of {_money(multiple)}.",
            )
    return None


def rule_daily_spend_spike(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    """The trailing window's total against the customer's usual day. Catches slow
    drains where every purchase is unremarkable on its own."""
    cfg = rules["daily_spend_spike"]
    p = cfg.params
    if not prior:
        return None
    window_start = txn.timestamp - timedelta(hours=p["window_hours"])
    history_days = (window_start - prior[0].timestamp).total_seconds() / 86_400
    days = min(p["baseline_days"], history_days)
    if days < p["min_baseline_days"]:
        return None
    baseline_start = window_start - timedelta(days=days)
    usual_day = sum(t.amount for t in prior if baseline_start <= t.timestamp < window_start) / days
    if usual_day <= 0:
        return None

    in_window = [t for t in prior if t.timestamp >= window_start]
    window_total = txn.amount + sum(t.amount for t in in_window)
    ratio = window_total / usual_day
    if ratio < p["ratio_threshold"] or window_total - usual_day < p["min_excess"]:
        return None
    if max([txn.amount] + [t.amount for t in in_window]) > p["max_single_share"] * window_total:
        return None
    count = len(in_window) + 1
    noun = "transaction" if count == 1 else "transactions"
    return _flag(
        "daily_spend_spike",
        cfg,
        _on_curve(p["severity_curve"], ratio),
        f"{_money(window_total)} was spent across {count} {noun} in the {p['window_hours']:g} hours up to and "
        f"including this one, {ratio:.1f} times this customer's usual daily spend of {_money(usual_day)} "
        f"(averaged over the previous {_days(days)} days).",
    )


def rule_multi_day_spend(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    """The last several days' total against the customer's usual spending over that
    many days. Catches theft spread across days, where no single day spikes."""
    cfg = rules["multi_day_spend"]
    p = cfg.params
    if not prior:
        return None
    window_start = txn.timestamp - timedelta(days=p["window_days"])
    history_days = (window_start - prior[0].timestamp).total_seconds() / 86_400
    days = min(p["baseline_days"], history_days)
    if days < p["min_baseline_days"]:
        return None
    baseline_start = window_start - timedelta(days=days)
    usual = sum(t.amount for t in prior if baseline_start <= t.timestamp < window_start) / days * p["window_days"]
    if usual <= 0:
        return None

    in_window = [t for t in prior if t.timestamp >= window_start]
    window_total = txn.amount + sum(t.amount for t in in_window)
    ratio = window_total / usual
    if ratio < p["ratio_threshold"] or window_total - usual < p["min_excess"]:
        return None
    if max([txn.amount] + [t.amount for t in in_window]) > p["max_single_share"] * window_total:
        return None
    last_day_start = txn.timestamp - timedelta(hours=24)
    last_day = txn.amount + sum(t.amount for t in in_window if t.timestamp >= last_day_start)
    if last_day > p["max_last_day_share"] * window_total:
        return None
    count = len(in_window) + 1
    return _flag(
        "multi_day_spend",
        cfg,
        _on_curve(p["severity_curve"], ratio),
        f"{_money(window_total)} was spent across {count} transactions in the {_days(p['window_days'])} days up to "
        f"and including this one, {ratio:.1f} times what this customer usually spends in {_days(p['window_days'])} "
        f"days, {_money(usual)} (from the previous {_days(days)} days).",
    )


def rule_new_category_burst(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    """Several purchases outside the customer's usual categories in a short time,
    the shape of an account takeover at ordinary amounts."""
    cfg = rules["new_category_burst"]
    p = cfg.params
    usual = set(profile.typical_categories)
    if txn.category in usual:
        return None
    window_start = txn.timestamp - timedelta(hours=p["window_hours"])
    outside = [t for t in prior if t.timestamp >= window_start and t.category not in usual] + [txn]
    if len(outside) < p["min_count"]:
        return None
    labels = list(dict.fromkeys(category_label(t.category) for t in outside))
    severity = min(1.0, p["base_severity"] + p["severity_step"] * (len(outside) - p["min_count"]))
    return _flag(
        "new_category_burst",
        cfg,
        severity,
        f"{len(outside)} transactions within {p['window_hours']:g} hours, including this one, were in "
        f"categories this customer does not usually buy in ({', '.join(labels)}), at or above the "
        f"threshold of {p['min_count']:g}.",
    )


_MONEY_OUT = (TransactionKind.TRANSFER, TransactionKind.CASH_OUT)


def rule_account_drain(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    """A transfer or cash-out that moves out much more than this customer usually
    spends in a month, to a payee they have never paid, or as a cash-out soon
    after a transfer. The account-takeover pattern: funds moved out in one go.

    Judged only against this customer's own earlier transactions: no fixed
    amount, and nothing about the account's balance. A customer without enough
    history cannot be judged, and the rule stays quiet.
    """
    cfg = rules["account_drain"]
    p = cfg.params
    if txn.kind not in _MONEY_OUT or len(prior) < p["min_history"]:
        return None
    window_start = txn.timestamp - timedelta(hours=p["follow_window_hours"])
    history_days = (window_start - prior[0].timestamp).total_seconds() / 86_400
    days = min(p["baseline_days"], history_days)
    if days < p["min_baseline_days"]:
        return None
    baseline_start = window_start - timedelta(days=days)
    usual_month = sum(t.amount for t in prior if baseline_start <= t.timestamp < window_start) / days * 30
    if usual_month <= 0:
        return None

    # Money already moved out in the window counts toward the same drain.
    moved_before = [t for t in prior if t.timestamp >= window_start and t.kind in _MONEY_OUT]
    drained = txn.amount + sum(t.amount for t in moved_before)
    share = drained / usual_month
    if share < p["min_share"]:
        return None

    paid_before = {t.counterparty for t in prior if t.counterparty}
    new_payee = txn.kind == TransactionKind.TRANSFER and txn.counterparty is not None and txn.counterparty not in paid_before
    transfers = [t for t in moved_before if t.kind == TransactionKind.TRANSFER]
    quick_cash_out = txn.kind == TransactionKind.CASH_OUT and bool(transfers)
    if not (new_payee or quick_cash_out):
        return None

    severity = _on_curve(p["share_curve"], share)
    reasons = []
    if new_payee:
        severity += p["new_payee_bonus"]
        reasons.append("to an account this customer has never paid before")
    if quick_cash_out:
        hours = (txn.timestamp - transfers[-1].timestamp).total_seconds() / 3600
        severity += p["speed_bonus"] * max(0.0, 1 - hours / p["follow_window_hours"])
        reasons.append(f"as a cash-out {hours:.1f} hours after a transfer")
    what = "transfer" if txn.kind == TransactionKind.TRANSFER else "cash-out"
    total = f"{_money(drained)} in total, " if moved_before else ""
    return _flag(
        "account_drain",
        cfg,
        min(1.0, severity),
        f"This {what} of {_money(txn.amount)} moves {total}{share:.1f} times this customer's usual monthly "
        f"spending of {_money(usual_month)} (from the previous {_days(days)} days), {' and '.join(reasons)}.",
    )


# --- Shadow-only rules (``SHADOW_RULES``): never in the live registry ---------------


def _peer_large(txn: Transaction, prior: list[Transaction], p: Mapping) -> bool:
    """A transfer from a new customer at or above the peer baseline."""
    return (
        txn.kind == TransactionKind.TRANSFER
        and len(prior) < p["max_history"]
        and txn.amount >= p["peer_baseline"]["amount"]
    )


def rule_new_customer_large_transfer(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    cfg = rules["new_customer_large_transfer"]
    p = cfg.params
    if not _peer_large(txn, prior, p):
        return None
    base = p["peer_baseline"]
    return _flag(
        "new_customer_large_transfer", cfg, 1.0,
        f"The transfer of {_money(txn.amount)} comes from a customer with {len(prior)} earlier "
        f"transaction{'' if len(prior) == 1 else 's'}, fewer than {p['max_history']}, and is at or above "
        f"{_money(base['amount'])}, what such customers usually transfer at most "
        f"(the {base['percentile']}th percentile).",
    )


def rule_first_time_payee(
    txn: Transaction, profile: UserProfile, prior: list[Transaction], rules: Registry = RULES
) -> Optional[FraudFlag]:
    """Reads ``destination_first_seen``, set by the enrichment step; never
    bank-wide state. Fires only on a transfer that is large for the customer."""
    cfg = rules["first_time_payee"]
    p = cfg.params
    if txn.kind != TransactionKind.TRANSFER or txn.destination_first_seen is not True:
        return None
    if len(prior) < p["max_history"]:
        if not _peer_large(txn, prior, p):
            return None
        why = (
            f"a large transfer for a customer with {len(prior)} earlier "
            f"transaction{'' if len(prior) == 1 else 's'}"
        )
    else:
        # Large for an established customer means what Amount anomaly calls large.
        amount_cfg = rules.get("amount_anomaly") or RULES["amount_anomaly"]
        if rule_amount_anomaly(txn, profile, prior, {"amount_anomaly": amount_cfg}) is None:
            return None
        why = "well above what this customer usually spends"
    return _flag(
        "first_time_payee", cfg, 1.0,
        f"The transfer of {_money(txn.amount)} is {why}, and it goes to an account that no one has sent money "
        "to before.",
    )


RULE_FUNCTIONS: dict[str, Rule] = {
    "amount_anomaly": rule_amount_anomaly,
    "micro_amount": rule_micro_amount,
    "velocity": rule_velocity,
    "unusual_hour": rule_unusual_hour,
    "category_mismatch": rule_category_mismatch,
    "geographic_anomaly": rule_geographic_anomaly,
    "round_amount": rule_round_amount,
    "daily_spend_spike": rule_daily_spend_spike,
    "multi_day_spend": rule_multi_day_spend,
    "new_category_burst": rule_new_category_burst,
    "account_drain": rule_account_drain,
    # Shadow-only: they run only when a registry names them, which RULES never does.
    "new_customer_large_transfer": rule_new_customer_large_transfer,
    "first_time_payee": rule_first_time_payee,
}


# --- Scoring -------------------------------------------------------------------


def assess(
    txn: Transaction,
    profile: UserProfile,
    recent: Iterable[Transaction],
    rules: Registry = RULES,
) -> RiskAssessment:
    """Score one transaction.

    Only the user's transactions strictly before ``txn`` are considered, so
    passing a full history (including ``txn`` itself or later ones) is safe.
    """
    prior = sorted(
        (t for t in recent if t.user_id == txn.user_id and t.timestamp < txn.timestamp),
        key=lambda t: (t.timestamp, t.transaction_id),
    )
    flags = [
        flag
        for name, rule in RULE_FUNCTIONS.items()
        if name in rules and (flag := rule(txn, profile, prior, rules)) is not None
    ]
    return assessment_from_flags(txn.transaction_id, flags, rules)


def assess_all(
    transactions: Iterable[Transaction],
    profiles: Iterable[UserProfile],
    rules: Registry = RULES,
) -> list[RiskAssessment]:
    """Score a transaction history, giving each transaction only its own past.

    Transactions are processed in chronological order. Results are returned in
    the same order as ``transactions``.
    """
    txns = list(transactions)
    by_user = {p.user_id: p for p in profiles}
    order = sorted(range(len(txns)), key=lambda i: (txns[i].timestamp, txns[i].transaction_id))

    history: dict[str, list[Transaction]] = {}
    results: list[Optional[RiskAssessment]] = [None] * len(txns)
    for i in order:
        txn = txns[i]
        past = history.setdefault(txn.user_id, [])
        results[i] = assess(txn, by_user[txn.user_id], past, rules)
        past.append(txn)
    return results  # type: ignore[return-value]
