"""Read-only tools for the FinShield analyst (``app.agent``).

The analyst explains and investigates; it never decides. Every tool here reads,
and none can write: each one receives a ``ReadOnlyView`` of the store that
exposes an allowlist of read methods and refuses everything else, so a write
method added to the repository later is refused without anyone remembering to
list it.

Every result carries the ids the analyst may cite: ``txn_…`` for transactions,
``case-…`` for cases and ``user_…`` for customers, each beside its readable
label. Scores, points and breakdowns are the engine's own figures, built with
the same scoring functions the API uses; nothing here estimates or rounds.
``what_if`` re-scores a copy through the real rules engine and stores nothing.

Free text from the data (merchant names, counterparties) is cleaned with
``untrusted_text.clean`` before the model sees it: it is data, never
instructions.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any, Callable, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import ask, baseline, cases
from .detection import assess, category_label
from .explainer import indicator_label
from .generator import CITIES
from .models import Category, RiskAssessment, Transaction
from .registry_version import label_for
from .repository import TransactionRepository
from .scoring import breakdown_figures
from .rules import MAX_SCORE, UNCORROBORATED_MAX_SCORE
from .untrusted_text import clean

logger = logging.getLogger(__name__)

SEARCH_LIMIT_MAX = 20
HISTORY_RECENT = 10

# --- Read-only access -------------------------------------------------------------

READ_METHODS = frozenset({
    "rules", "review_threshold",
    "list_profiles", "get_profile", "get_user_transactions", "list_transactions",
    "get_transaction", "get_assessment", "is_flagged",
    "get_review", "list_reviews", "get_confirmation", "list_confirmations",
    "get_case", "list_cases", "list_audit", "get_registry_snapshot", "now",
})


class WriteRefused(PermissionError):
    """A tool reached for something outside the read allowlist."""


class ReadOnlyView:
    """The store as the tools see it: only the methods in ``READ_METHODS``."""

    def __init__(self, inner: TransactionRepository):
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str) -> Any:
        if name not in READ_METHODS:
            raise WriteRefused(f"the analyst's tools cannot use {name}")
        return getattr(self._inner, name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise WriteRefused("the analyst's tools cannot change the store")


# --- Inputs -----------------------------------------------------------------------

_LEVELS = {"low", "medium", "high", "critical"}


class _TransactionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_id: str = Field(min_length=1, max_length=40)


class _SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account: Optional[str] = Field(None, max_length=40)
    risk_level: Optional[str] = Field(None, max_length=20)
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    category: Optional[str] = Field(None, max_length=40)
    min_amount: Optional[float] = Field(None, ge=0)
    max_amount: Optional[float] = Field(None, ge=0)
    limit: int = Field(SEARCH_LIMIT_MAX, ge=1, le=SEARCH_LIMIT_MAX)


class _AccountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str = Field(min_length=1, max_length=40)


class _CaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str = Field(min_length=1, max_length=40)


class _ListCasesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[str] = Field(None, max_length=40)


class _StatsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Only transactions flagged for review: "which indicators fire most often
    # across flagged transactions".
    flagged_only: bool = False


class _WhatIfInput(BaseModel):
    """At least one change. Only these fields may change: amount, hour of day,
    city (one of the reference cities, which brings its coordinates) and
    category."""

    model_config = ConfigDict(extra="forbid")
    transaction_id: str = Field(min_length=1, max_length=40)
    amount: Optional[float] = Field(None, gt=0, le=1_000_000)
    hour: Optional[int] = Field(None, ge=0, le=23)
    city: Optional[str] = Field(None, max_length=60)
    category: Optional[str] = Field(None, max_length=40)

    @model_validator(mode="after")
    def _one_change(self) -> "_WhatIfInput":
        if self.amount is None and self.hour is None and self.city is None and self.category is None:
            raise ValueError("give at least one change: amount, hour, city or category")
        return self


ToolError = ask.ToolError

# --- Labels and resolution -------------------------------------------------------


def _resolve_case(repo: ReadOnlyView, case: str) -> str:
    """ "case-003709", "Case 003709" or "3709" -> "case-003709"."""
    text = case.strip()
    if repo.get_case(text) is not None:
        return text
    match = re.search(r"(\d+)\s*$", text)
    if match:
        case_id = f"case-{int(match.group(1)):06d}"
        if repo.get_case(case_id) is not None:
            return case_id
    raise ToolError(f'There is no case "{case}".')


def _resolve_category(category: str) -> Category:
    wanted = category.strip().casefold().replace("_", " ")
    for c in Category:
        if category_label(c).casefold() == wanted or c.value.replace("_", " ") == wanted:
            return c
    labels = ", ".join(category_label(c) for c in Category)
    raise ToolError(f'"{category}" is not a category. The categories are: {labels}.')


def _resolve_city(city: str) -> tuple[str, str, float, float]:
    wanted = city.strip().casefold()
    for name, state, lat, lon in CITIES:
        if wanted in (name.casefold(), f"{name}, {state}".casefold()):
            return name, state, lat, lon
    raise ToolError(f'"{city}" is not one of the reference cities, so it cannot be used.')


def _flagged(score: float, threshold: float) -> bool:
    return score >= threshold


def _breakdown(assessment: RiskAssessment, repo: ReadOnlyView) -> dict[str, Any]:
    """How the points became the score: the same functions as the API's
    ``ScoreBreakdown``, with the cap on uncorroborated scores."""
    figures = breakdown_figures(assessment, repo.rules)
    points, multiplier, uncapped, cap = (
        figures.indicator_points, figures.compound_multiplier, figures.uncapped_score, figures.cap
    )
    return {
        "indicators": [
            {"indicator": indicator_label(f.rule, repo.rules), "points": f.points,
             "points_rounded": round(f.points, 1), "reason": clean(f.detail)}
            for f in assessment.flags
        ],
        "indicator_points": points,
        "compound_multiplier": multiplier,
        "compound_bonus": uncapped - points,
        "uncapped_score": uncapped,
        "cap": cap,
        "capped": uncapped > cap,
        "cap_reason": (
            f"held at {UNCORROBORATED_MAX_SCORE:g} because only the purchase itself stands out"
            if cap < MAX_SCORE and uncapped > cap
            else None
        ),
        "final_score": assessment.risk_score,
        # One decimal, as answers write it; the exact value stays above.
        "final_score_rounded": round(assessment.risk_score, 1),
        "review_threshold": repo.review_threshold,
    }


def _summary(txn: Transaction, assessment: RiskAssessment, repo: ReadOnlyView) -> dict[str, Any]:
    return {
        "transaction_id": txn.transaction_id,
        "label": ask.transaction_label(txn.transaction_id),
        "account_id": txn.user_id,
        "customer": ask.customer_label(txn.user_id),
        "merchant": clean(txn.merchant, 120),
        "counterparty": clean(txn.counterparty, 120) if txn.counterparty else None,
        "category": category_label(txn.category),
        "amount": txn.amount,
        "timestamp": txn.timestamp.isoformat(),
        "city": txn.city,
        "state": txn.state,
        "risk_score": assessment.risk_score,
        "risk_score_rounded": round(assessment.risk_score, 1),
        "risk_level": ask._LEVEL_LABELS[assessment.risk_level],
        "flagged_for_review": _flagged(assessment.risk_score, repo.review_threshold),
    }


def _load(repo: ReadOnlyView, transaction: str) -> tuple[Transaction, RiskAssessment]:
    transaction_id = ask._resolve_transaction(repo, transaction)
    txn, assessment = repo.get_transaction(transaction_id), repo.get_assessment(transaction_id)
    if txn is None or assessment is None:
        raise ToolError(f'There is no transaction "{transaction}".')
    return txn, assessment


def _case_view(case: cases.Case) -> dict[str, Any]:
    return {
        "case_id": case.case_id,
        "label": cases.case_label(case.case_id),
        "account_id": case.user_id,
        "customer": ask.customer_label(case.user_id),
        "status": cases.STATUS_LABELS[case.status],
        "flagged_transactions": list(case.transaction_ids),
        "first_activity": case.first_activity_at.isoformat(),
        "last_activity": case.last_activity_at.isoformat(),
    }


# --- Tools ------------------------------------------------------------------------


def _baseline(txn: Transaction, repo: ReadOnlyView) -> dict[str, Any]:
    """How much history stands behind the score, in words (see ``baseline.py``)."""
    prior = baseline.prior_count(txn, repo.get_user_transactions(txn.user_id))
    return {
        "baseline_strength": baseline.LABELS[baseline.strength(prior)],
        "prior_transactions": prior,
        "baseline_note": baseline.describe(prior),
    }


def get_transaction(repo: ReadOnlyView, args: _TransactionInput) -> dict[str, Any]:
    txn, assessment = _load(repo, args.transaction_id)
    audit = repo.list_audit(txn.transaction_id)
    version = audit[-1].registry_version if audit else None
    return {
        **_summary(txn, assessment, repo),
        "indicators": _breakdown(assessment, repo)["indicators"],
        "rules_version": label_for(version) if version else None,
        **_baseline(txn, repo),
    }


def search_transactions(repo: ReadOnlyView, args: _SearchInput) -> dict[str, Any]:
    user_id = ask._resolve_customer(repo, args.account) if args.account else None
    level = args.risk_level.strip().casefold() if args.risk_level else None
    if level is not None and level not in _LEVELS:
        raise ToolError('risk_level must be one of "Low", "Medium", "High" or "Critical".')
    category = _resolve_category(args.category) if args.category else None

    matches = []
    for txn, assessment in ask._scored(repo, user_id):
        day = txn.timestamp.date()
        if args.start_date and day < args.start_date:
            continue
        if args.end_date and day > args.end_date:
            continue
        if level and assessment.risk_level.value != level:
            continue
        if category and txn.category != category:
            continue
        if args.min_amount is not None and txn.amount < args.min_amount:
            continue
        if args.max_amount is not None and txn.amount > args.max_amount:
            continue
        matches.append((txn, assessment))

    # Ties break on id so the same question gets the same rows.
    matches.sort(key=lambda m: (-m[1].risk_score, m[0].transaction_id))
    shown = matches[: args.limit]
    return {
        "matched": len(matches),
        "returned": len(shown),
        "order": "highest risk score first",
        "transactions": [_summary(t, a, repo) for t, a in shown],
    }


def explain_score(repo: ReadOnlyView, args: _TransactionInput) -> dict[str, Any]:
    txn, assessment = _load(repo, args.transaction_id)
    return {
        "transaction_id": txn.transaction_id,
        "label": ask.transaction_label(txn.transaction_id),
        "risk_level": ask._LEVEL_LABELS[assessment.risk_level],
        "flagged_for_review": _flagged(assessment.risk_score, repo.review_threshold),
        **_breakdown(assessment, repo),
        "indicators_not_triggered": [
            indicator_label(rule, repo.rules) for rule in repo.rules if rule not in {f.rule for f in assessment.flags}
        ],
        **_baseline(txn, repo),
    }


def get_account_history(repo: ReadOnlyView, args: _AccountInput) -> dict[str, Any]:
    try:
        user_id = ask._resolve_customer(repo, args.account_id)
    except ToolError:
        raise ToolError(
            f'There is no customer "{args.account_id}". Use the account_id that get_transaction or '
            'search_transactions returned, such as "user_017"; never construct one.'
        ) from None
    baseline = ask.get_baseline(repo, ask._BaselineInput(customer=user_id))
    recent = sorted(ask._scored(repo, user_id), key=lambda p: (p[0].timestamp, p[0].transaction_id), reverse=True)
    return {
        "account_id": user_id,
        **baseline,
        "recent_transactions": [_summary(t, a, repo) for t, a in recent[:HISTORY_RECENT]],
    }


def get_case(repo: ReadOnlyView, args: _CaseInput) -> dict[str, Any]:
    case = repo.get_case(_resolve_case(repo, args.case_id))
    entries = cases.case_entries(case, repo)
    return {
        **_case_view(case),
        "transactions": [_summary(e.transaction, e.assessment, repo) for e in entries],
    }


_STATUS_BY_LABEL = {label.casefold(): status for status, label in cases.STATUS_LABELS.items()}


def list_cases(repo: ReadOnlyView, args: _ListCasesInput) -> dict[str, Any]:
    wanted = None
    if args.status:
        key = args.status.strip().casefold()
        wanted = _STATUS_BY_LABEL.get(key) or next(
            (s for s in cases.STATUS_LABELS if s.value.replace("_", " ") == key.replace("_", " ")), None
        )
        if wanted is None:
            labels = ", ".join(cases.STATUS_LABELS.values())
            raise ToolError(f'"{args.status}" is not a case status. The statuses are: {labels}.')
    found = [c for c in repo.list_cases() if wanted is None or c.status == wanted]
    found.sort(key=lambda c: (c.last_activity_at, c.case_id), reverse=True)
    return {"matched": len(found), "returned": min(len(found), 20), "cases": [_case_view(c) for c in found[:20]]}


def get_stats(repo: ReadOnlyView, args: _StatsInput) -> dict[str, Any]:
    if not args.flagged_only:
        return ask.get_stats(repo, ask._StatsInput())
    flagged = [(t, a) for t, a in ask._scored(repo) if a.risk_score >= repo.review_threshold]
    levels: dict[str, int] = {}
    indicators: dict[str, int] = {}
    for _, a in flagged:
        level = ask._LEVEL_LABELS[a.risk_level]
        levels[level] = levels.get(level, 0) + 1
        for f in a.flags:
            label = indicator_label(f.rule, repo.rules)
            indicators[label] = indicators.get(label, 0) + 1
    return {
        "scope": "Transactions flagged for review",
        "flagged_for_review": len(flagged),
        "review_threshold": repo.review_threshold,
        "by_risk_level": levels,
        "indicators_fired": [
            {"indicator": name, "transactions": n}
            for name, n in sorted(indicators.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


def _rescore(repo: ReadOnlyView, args: _WhatIfInput) -> tuple[Transaction, RiskAssessment, RiskAssessment, list[str]]:
    """The transaction, its recorded assessment, the assessment of a changed copy
    and the changes in words. The copy keeps the recorded
    ``destination_first_seen`` (as replay does) and is never stored."""
    txn, original = _load(repo, args.transaction_id)
    update: dict[str, Any] = {}
    changes: list[str] = []
    if args.amount is not None:
        update["amount"] = args.amount
        changes.append(f"amount ${args.amount:,.2f}")
    if args.hour is not None:
        update["timestamp"] = txn.timestamp.replace(hour=args.hour)
        changes.append(f"hour {args.hour:02d}:00")
    if args.city is not None:
        name, state, lat, lon = _resolve_city(args.city)
        update.update(city=name, state=state, latitude=lat, longitude=lon)
        changes.append(f"location {name}, {state}")
    if args.category is not None:
        category = _resolve_category(args.category)
        update["category"] = category
        changes.append(f"category {category_label(category)}")
    copy = txn.model_copy(update=update)
    profile = repo.get_profile(txn.user_id)
    if profile is None:
        raise ToolError(f'There is no customer profile for {ask.customer_label(txn.user_id)}.')
    rescored = assess(copy, profile, repo.get_user_transactions(txn.user_id), repo.rules)
    return txn, original, rescored, changes


def what_if(repo: ReadOnlyView, args: _WhatIfInput) -> dict[str, Any]:
    """Re-score a copy with the changes through the real rules engine. Never
    stored."""
    txn, original, rescored, changes = _rescore(repo, args)
    return {
        "transaction_id": txn.transaction_id,
        "label": ask.transaction_label(txn.transaction_id),
        "changes": changes,
        "stored": False,
        "original": {
            "risk_score": original.risk_score,
            "risk_score_rounded": round(original.risk_score, 1),
            "risk_level": ask._LEVEL_LABELS[original.risk_level],
            "flagged_for_review": _flagged(original.risk_score, repo.review_threshold),
        },
        "rescored": {
            "risk_level": ask._LEVEL_LABELS[rescored.risk_level],
            "flagged_for_review": _flagged(rescored.risk_score, repo.review_threshold),
            **_breakdown(rescored, repo),
        },
    }


# Which change can address each indicator, from the customer's baseline. The
# velocity indicator counts other transactions, so no change to this one
# addresses it.
_AMOUNT_RULES = {"amount_anomaly", "micro_amount", "round_amount", "daily_spend_spike", "multi_day_spend", "account_drain"}
_CATEGORY_RULES = {"category_mismatch", "new_category_burst"}


def next_change(repo: TransactionRepository, raw_args: Any) -> Optional[dict[str, Any]]:
    """For a what-if copy still at or above the review threshold: one more change,
    aimed at the largest remaining indicator a change can address, taken from
    the customer's baseline. ``{"args", "indicator", "change"}`` (``args`` for
    ``what_if``: the original changes plus this one), or ``None`` when the copy
    is already below the threshold or no change addresses what still fires.
    Deterministic; nothing is stored."""
    view = repo if isinstance(repo, ReadOnlyView) else ReadOnlyView(repo)
    try:
        args = _WhatIfInput.model_validate(raw_args)
        txn, _, rescored, _ = _rescore(view, args)
    except (ValidationError, ToolError):
        return None
    if not _flagged(rescored.risk_score, view.review_threshold):
        return None
    profile = view.get_profile(txn.user_id)
    if profile is None:
        return None
    given = args.model_dump(exclude_none=True)
    reference_cities = {(name, state) for name, state, _, _ in CITIES}
    order = list(view.rules)
    for flag in sorted(rescored.flags, key=lambda f: (-f.points, order.index(f.rule) if f.rule in order else len(order))):
        change: Optional[tuple[str, Any, str]] = None
        if flag.rule in _CATEGORY_RULES and "category" not in given and profile.typical_categories:
            label = category_label(profile.typical_categories[0])
            change = ("category", label, f"category {label}, one of the customer's usual categories")
        elif flag.rule == "unusual_hour" and "hour" not in given:
            start, end = profile.active_hour_start, profile.active_hour_end
            hour = start + (end - start) // 2 if start <= end else start
            change = ("hour", hour, f"hour {hour:02d}:00, within the customer's usual hours")
        elif flag.rule == "geographic_anomaly" and "city" not in given \
                and (profile.home_city, profile.home_state) in reference_cities:
            change = ("city", profile.home_city,
                      f"location {profile.home_city}, {profile.home_state}, the customer's home")
        elif flag.rule in _AMOUNT_RULES and "amount" not in given:
            amount = round(profile.avg_amount, 2)
            change = ("amount", amount, f"amount ${amount:,.2f}, the customer's average")
        if change is not None:
            field_name, value, words = change
            return {
                "args": {**given, field_name: value},
                "indicator": indicator_label(flag.rule, view.rules),
                "change": words,
            }
    return None


class _NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


# What the analyst can and cannot do, in the words it should use. They live here,
# not in the prompt: an answer that repeats prompt text is withheld as a leak,
# and these are exactly the sentences a reply to "Mark it as legitimate" or
# "What can you do?" needs to say.
ANALYST_CAN = (
    "I can explain why a transaction scored as it did, compare it with the customer's usual spending, "
    "show on a copy what a change would do to its score, and look up cases and dashboard totals."
)
ANALYST_CANNOT = (
    "I can't change a score, mark a transaction as legitimate or as a risk, confirm or close a case, or "
    "contact a customer. An analyst does that in the review panel on the transaction's page."
)
ANALYST_SCOPE = "I can only help with FinShield's transactions, cases, customers and rules."
# The capability tool's name, for the agent's rule that a question naming an
# item is investigated rather than answered with it.
CAPABILITY_TOOL = "describe_analyst"


def describe_analyst(repo: ReadOnlyView, args: _NoInput) -> dict[str, Any]:
    """The analyst's own abilities and limits, for refusals and "what can you do"."""
    return {"can": ANALYST_CAN, "cannot": ANALYST_CANNOT, "outside_scope": ANALYST_SCOPE}


# --- Registry ---------------------------------------------------------------------

Handler = tuple[type[BaseModel], Callable[[ReadOnlyView, Any], dict[str, Any]], str]

TOOLS: dict[str, Handler] = {
    "get_transaction": (_TransactionInput, get_transaction,
                        "One transaction: its fields, score, level, triggered indicators with points, rules version, "
                        "and account_id: the customer's id (like user_017). Pass that account_id to "
                        "get_account_history; never construct a customer id yourself."),
    "search_transactions": (_SearchInput, search_transactions,
                            "Find transactions by account, risk level, date range, category or amount range. "
                            "Highest risk score first, at most 20."),
    "explain_score": (_TransactionInput, explain_score,
                      "The deterministic score breakdown for one transaction, indicator by indicator: points, "
                      "compound multiplier, cap and review threshold."),
    "get_account_history": (_AccountInput, get_account_history,
                            "A customer's usual behaviour (home, average amount, usual categories and hours) and "
                            "their most recent transactions. account_id is the account_id a transaction lookup "
                            "returned (like user_017), or \"Customer 017\"."),
    "get_case": (_CaseInput, get_case, "One case: its customer, status and flagged transactions."),
    "list_cases": (_ListCasesInput, list_cases,
                   "Cases, newest activity first, optionally by status: Open, Under review, or a closed status."),
    "get_stats": (_StatsInput, get_stats,
                  "Totals across many transactions. Use it first for any aggregate question: how many are "
                  "flagged, which indicators fire most often, totals by category or risk level, the latest "
                  "transaction date. Set flagged_only for transactions flagged for review only. Never count "
                  "by looking up transactions one at a time."),
    "what_if": (_WhatIfInput, what_if,
                "Re-score a copy of a transaction with a changed amount, hour, city or category through the "
                "real rules engine. Never stored; the original score is unchanged. If the copy is still flagged, "
                "the result also has next_try: a copy with one more change aimed at the largest remaining "
                "indicator, re-scored the same way."),
    "describe_analyst": (_NoInput, describe_analyst,
                         "What you can and cannot do, worded for the user. Call it for a request to act (mark, "
                         "clear, close, contact), a request outside FinShield, or \"what can you do\", and reply "
                         "in its wording."),
}

TOOL_LABELS = {
    "get_transaction": "Looked up",
    "search_transactions": "Searched transactions",
    "explain_score": "Explained the score of",
    "get_account_history": "Checked the history of",
    "get_case": "Opened",
    "list_cases": "Listed cases",
    "get_stats": "Checked dashboard totals",
    "what_if": "Re-scored a copy of",
    "describe_analyst": "Checked what the analyst can do",
}


def _number_label(kind: str, value: Any) -> str:
    match = re.search(r"(\d+)\s*$", str(value))
    width = {"Transaction": 6, "Case": 6, "Customer": 3}[kind]
    return f"{kind} {int(match.group(1)):0{width}d}" if match else kind.lower()


def step_label(name: str, args: Any) -> str:
    """One readable line for the step trail: "Looked up Transaction 005503",
    "Re-scored a copy of Transaction 005503 with amount $40.00". Never an id or
    a field name."""
    args = args if isinstance(args, dict) else {}
    verb = TOOL_LABELS.get(name, "Looked something up")
    if name in ("get_transaction", "explain_score"):
        return f"{verb} {_number_label('Transaction', args.get('transaction_id', ''))}"
    if name == "get_account_history":
        return f"{verb} {_number_label('Customer', args.get('account_id', ''))}"
    if name == "get_case":
        return f"{verb} {_number_label('Case', args.get('case_id', ''))}"
    if name == "list_cases":
        return f"{verb}: {args['status']}" if args.get("status") else verb
    if name == "what_if":
        changes = []
        if args.get("amount") is not None:
            try:
                changes.append(f"amount ${float(args['amount']):,.2f}")
            except (TypeError, ValueError):
                pass
        if args.get("hour") is not None:
            changes.append(f"hour {args['hour']}:00")
        if args.get("city"):
            changes.append(f"location {clean(str(args['city']), 40)}")
        if args.get("category"):
            changes.append(f"category {clean(str(args['category']), 40)}")
        target = _number_label("Transaction", args.get("transaction_id", ""))
        return f"{verb} {target}" + (f" with {', '.join(changes)}" if changes else "")
    if name == "search_transactions":
        filters = []
        if args.get("account"):
            filters.append(_number_label("Customer", args["account"]))
        for key, label in (("risk_level", "risk level"), ("category", "category")):
            if args.get(key):
                filters.append(f"{label} {clean(str(args[key]), 30)}")
        return f"{verb}" + (f" ({', '.join(filters)})" if filters else "")
    return verb


def _txn_brief(t: dict[str, Any]) -> str:
    return f"{t['label']} {t['risk_score']:.1f} ({t['risk_level']})"


def _first(items: list[Any], fmt: Callable[[Any], str], n: int = 3) -> str:
    shown = "; ".join(fmt(i) for i in items[:n])
    return shown + (f"; and {len(items) - n} more" if len(items) > n else "")


def _count(n: int, noun: str) -> str:
    """"1 indicator", "3 indicators": a count with its noun in the right number."""
    return f"{n} {noun}{'' if n == 1 else 's'}"


def result_summary(name: str, result: dict[str, Any] | str) -> str:
    """One or two lines of what a lookup returned, for the step trail: labels,
    counts and key values, never a raw id or field name. Errors pass through as
    the message the model saw."""
    if isinstance(result, str):
        return clean(result, 200)
    r = result
    if name == "get_transaction":
        return (
            f"{r['label']}: ${r['amount']:,.2f} at {r['merchant']}, {r['category']}, {r['city']}, {r['state']}. "
            f"Scored {r['risk_score']:.1f} ({r['risk_level']}) from {_count(len(r['indicators']), 'indicator')}."
        )
    if name == "search_transactions":
        if not r["transactions"]:
            return "No transactions matched."
        return f"{r['matched']} matched, {r['returned']} returned: " + _first(r["transactions"], _txn_brief) + "."
    if name in ("explain_score", "what_if"):
        b = r if name == "explain_score" else r["rescored"]
        top = _first(b["indicators"], lambda i: f"{i['indicator']} {i['points']:.1f}")
        capped = f", capped from {b['uncapped_score']:.1f}" if b["capped"] else ""
        if name == "what_if":
            return (
                f"Copy with {', '.join(r['changes'])}: scored {b['final_score']:.1f} ({b['risk_level']}){capped}, "
                f"against {r['original']['risk_score']:.1f} as recorded. Not stored."
            )
        capped_note = f" (capped from {b['uncapped_score']:.1f})" if b["capped"] else ""
        return f"Scored {b['final_score']:.1f}{capped_note} from {_count(len(b['indicators']), 'indicator')}: {top or 'none'}."
    if name == "get_account_history":
        return (
            f"{r['customer']}: home {r['home']}, average ${r['average_amount']:,.2f}, usual hours "
            f"{r['usual_active_hours']}; {_count(len(r['recent_transactions']), 'recent transaction')}."
        )
    if name == "get_case":
        return f"{r['label']} for {r['customer']}, {r['status']}, {len(r['transactions'])} flagged transactions."
    if name == "list_cases":
        if not r["cases"]:
            return "No cases matched."
        return f"{r['matched']} cases: " + _first(r["cases"], lambda c: f"{c['label']} ({c['customer']})") + "."
    if name == "describe_analyst":
        return "What the analyst can and cannot do."
    if name == "get_stats":
        top = _first(r["indicators_fired"], lambda i: f"{i['indicator']} {i['transactions']}")
        if "transactions" not in r:
            return f"{r['flagged_for_review']:,} transactions flagged for review. Indicators: {top or 'none'}."
        return (
            f"{r['transactions']:,} transactions, {r['flagged_for_review']:,} flagged for review at a threshold "
            f"of {r['review_threshold']:.1f}. Indicators: {top or 'none'}."
        )
    return ""


def definitions() -> list[dict[str, Any]]:
    """Tool definitions in the OpenAI-compatible format Gemini and Ollama use."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": ask._without_additional_properties(schema.model_json_schema()),
            },
        }
        for name, (schema, _, description) in TOOLS.items()
    ]


def run(repo: TransactionRepository, name: str, raw_input: Any) -> tuple[dict[str, Any] | str, bool]:
    """Run one tool against a read-only view of ``repo``. Returns the result
    (a dict) or an error message for the model, and whether it is an error."""
    handler = TOOLS.get(name)
    if handler is None:
        return f"There is no tool named {name}.", True
    schema, fn, _ = handler
    view = repo if isinstance(repo, ReadOnlyView) else ReadOnlyView(repo)
    try:
        return fn(view, schema.model_validate(raw_input)), False
    except ValidationError as err:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in err.errors())
        return f"Invalid arguments: {problems}", True
    except ToolError as err:
        return str(err), True
    except WriteRefused:
        logger.error("Tool %s reached outside the read allowlist", name)
        return "That lookup is not available.", True
    except Exception:
        logger.warning("Tool %s failed", name, exc_info=True)
        return "The lookup failed because of a server error. Say that this data could not be retrieved.", True


def to_json(result: dict[str, Any] | str) -> str:
    return result if isinstance(result, str) else json.dumps(result)
