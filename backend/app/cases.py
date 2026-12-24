"""Case investigation: a customer's related flagged activity, grouped into one
case for an analyst to work through.

Grouping is deterministic. A customer's flagged transactions, oldest first,
form one case for as long as each arrives within the window (``CASE_WINDOW_HOURS``,
default 48) of the case's previous flagged transaction; a longer gap starts a new
case. Nothing here touches a score: cases read assessments, never change them.

The case summary is a narrative an analyst can edit and approve. The language
model may draft it, but every sentence must cite a transaction or an indicator
from the case, as ``[Transaction 000123]`` or ``[Indicator 2]``; a draft that
does not, or that breaks a writing rule, is replaced by a deterministic template.
A summary is never sent anywhere automatically.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional, Sequence

from . import llm, privacy
from .detection import _money, category_label
from .explainer import indicator_label, writing_violation
from .models import (
    Case,
    CaseStatus,
    CaseSummary,
    FraudFlag,
    Review,
    ReviewDecision,
    RiskAssessment,
    Transaction,
)
from .repository import TransactionRepository

logger = logging.getLogger("uvicorn.error")

DEFAULT_WINDOW_HOURS = 48.0
WINDOW_ENV = "CASE_WINDOW_HOURS"


def window_from_env(environ=os.environ) -> float:
    """``CASE_WINDOW_HOURS``, or 48. A value that is not a positive number is refused."""
    raw = environ.get(WINDOW_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_WINDOW_HOURS
    try:
        hours = float(raw)
    except ValueError:
        raise ValueError(f"{WINDOW_ENV} must be a number of hours, not {raw!r}") from None
    if not hours > 0 or hours == float("inf"):
        raise ValueError(f"{WINDOW_ENV} must be a positive number of hours, not {raw!r}")
    return hours


# --- Labels --------------------------------------------------------------------------

STATUS_LABELS = {
    CaseStatus.OPEN: "Open",
    CaseStatus.UNDER_REVIEW: "Under review",
    # The analyst's decision, worded as such: FinShield itself renders no verdicts.
    CaseStatus.CLOSED_FRAUD: "Closed: risk confirmed by analyst",
    CaseStatus.CLOSED_LEGITIMATE: "Closed: legitimate",
}


def case_label(case_id: str) -> str:
    """ "case-000123" -> "Case 000123"."""
    match = re.fullmatch(r"case-(\w+)", case_id)
    return f"Case {match.group(1)}" if match else "Case"


def transaction_ref(transaction_id: str) -> str:
    """ "txn_000123" -> "Transaction 000123": the citation form, never snake_case."""
    match = re.fullmatch(r"txn_(\w+)", transaction_id)
    return f"Transaction {match.group(1)}" if match else "Transaction"


# --- Grouping ------------------------------------------------------------------------


def case_id_for(first_transaction_id: str) -> str:
    """A case is named after its first flagged transaction, so the same data and
    window always give the same ids."""
    return "case-" + first_transaction_id.removeprefix("txn_")


def group_flagged(flagged: Iterable[Transaction], window_hours: float = DEFAULT_WINDOW_HOURS) -> list[Case]:
    """Group flagged transactions into cases: per customer, oldest first, a
    transaction joins the current case when it is at most ``window_hours`` after
    the case's previous transaction. Returned oldest case first."""
    if not window_hours > 0:
        raise ValueError("window_hours must be positive")
    window = timedelta(hours=window_hours)
    ordered = sorted(flagged, key=lambda t: (t.user_id, t.timestamp, t.transaction_id))
    groups: list[list[Transaction]] = []
    for txn in ordered:
        current = groups[-1] if groups else None
        if current and current[-1].user_id == txn.user_id and txn.timestamp - current[-1].timestamp <= window:
            current.append(txn)
        else:
            groups.append([txn])
    cases = [
        Case(
            case_id=case_id_for(g[0].transaction_id),
            user_id=g[0].user_id,
            transaction_ids=tuple(t.transaction_id for t in g),
            first_activity_at=g[0].timestamp,
            last_activity_at=g[-1].timestamp,
            window_hours=window_hours,
        )
        for g in groups
    ]
    return sorted(cases, key=lambda c: (c.first_activity_at, c.case_id))


def ensure_cases(repo: TransactionRepository, window_hours: Optional[float] = None) -> None:
    """Open a case for every group of flagged activity that has none yet. Cases
    already stored are left as they are, so an analyst's work is never reset."""
    hours = window_from_env() if window_hours is None else window_hours
    stored = {c.case_id for c in repo.list_cases()}
    for case in group_flagged(repo.list_transactions(flagged_only=True), hours):
        if case.case_id not in stored:
            repo.add_case(case)


# --- Status --------------------------------------------------------------------------


class InvalidTransition(ValueError):
    pass


_ALLOWED = {
    CaseStatus.OPEN: {CaseStatus.UNDER_REVIEW, CaseStatus.CLOSED_FRAUD, CaseStatus.CLOSED_LEGITIMATE},
    CaseStatus.UNDER_REVIEW: {CaseStatus.OPEN, CaseStatus.CLOSED_FRAUD, CaseStatus.CLOSED_LEGITIMATE},
    # A closed case is final: its labels have already been written.
    CaseStatus.CLOSED_FRAUD: set(),
    CaseStatus.CLOSED_LEGITIMATE: set(),
}


def can_transition(current: CaseStatus, new: CaseStatus) -> bool:
    return new in _ALLOWED[current]


def transition(case: Case, new: CaseStatus) -> Case:
    """``case`` with status ``new``. Raises ``InvalidTransition`` when not allowed."""
    if not can_transition(case.status, new):
        raise InvalidTransition(
            f"{case_label(case.case_id)} is {STATUS_LABELS[case.status].lower()} "
            f"and cannot move to {STATUS_LABELS[new].lower()}."
        )
    return case.model_copy(update={"status": new})


def start_review(case: Case) -> Case:
    """Working on an open case puts it under review; other statuses are kept."""
    return transition(case, CaseStatus.UNDER_REVIEW) if case.status is CaseStatus.OPEN else case


_LABEL_FOR = {
    CaseStatus.CLOSED_FRAUD: ReviewDecision.CONFIRMED,
    CaseStatus.CLOSED_LEGITIMATE: ReviewDecision.FALSE_POSITIVE,
}


def close_case(repo: TransactionRepository, case: Case, decision: CaseStatus, note: str, at: datetime) -> Case:
    """Close ``case`` with the analyst's ``decision`` and write it as a review
    label on every flagged transaction in the case: the analyst feedback data
    (``reviews``) that review stats and the tuning agent read. Replaces any
    earlier review of those transactions. Scores never change."""
    if not decision.closed:
        raise InvalidTransition("A case can only be closed as risk confirmed or legitimate.")
    closed = transition(case, decision).model_copy(update={"closed_at": at, "close_note": note})
    label = _LABEL_FOR[decision]
    review_note = f"{case_label(case.case_id)} closed. {note}".strip()
    for tid in case.transaction_ids:
        repo.save_review(Review(transaction_id=tid, decision=label, note=review_note, reviewed_at=at))
    return repo.save_case(closed)


# --- What the case holds ---------------------------------------------------------------


@dataclass(frozen=True)
class CaseIndicator:
    reference: str  # "Indicator 2"
    transaction_id: str
    flag: FraudFlag


@dataclass(frozen=True)
class CaseEntry:
    transaction: Transaction
    assessment: RiskAssessment
    indicators: tuple[CaseIndicator, ...]


def case_entries(case: Case, repo: TransactionRepository) -> list[CaseEntry]:
    """The case's flagged transactions, oldest first, with their indicators
    numbered across the whole case in the same order."""
    entries: list[CaseEntry] = []
    n = 0
    for tid in case.transaction_ids:
        txn, assessment = repo.get_transaction(tid), repo.get_assessment(tid)
        if txn is None or assessment is None:
            continue
        indicators = []
        for flag in assessment.flags:
            n += 1
            indicators.append(CaseIndicator(f"Indicator {n}", tid, flag))
        entries.append(CaseEntry(txn, assessment, tuple(indicators)))
    return entries


def references(entries: Sequence[CaseEntry]) -> set[str]:
    """Everything a summary may cite."""
    refs = {transaction_ref(e.transaction.transaction_id) for e in entries}
    refs |= {i.reference for e in entries for i in e.indicators}
    return refs


# --- Citation check ---------------------------------------------------------------------

_REF = r"(?:Transaction \d+|Indicator \d+)"
_CITATION_RE = re.compile(rf"\[\s*({_REF}(?:\s*[,;]\s*{_REF})*)\s*\]")
_REF_RE = re.compile(_REF)
# Sentence ends: punctuation followed by space and a capital letter or an opening
# bracket. "$1,234.56" and "3.5 miles" do not split.
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[])")
# Words whose full stop does not end a sentence. Names from the case itself
# ("Tiffany & Co.", "St. Louis") are protected too: see ``citation_problem``.
_ABBREVIATION_RE = re.compile(r"(?:\b(?:Co|Corp|Inc|Ltd|St|Ave|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|No|vs)|\b[A-Z])\.$")


def sentences(text: str, names: Iterable[str] = ()) -> list[str]:
    """``text`` split into sentences. A full stop inside one of ``names`` (the
    case's merchants and cities) or after a common abbreviation does not end one."""
    text = " ".join(text.split())
    shielded = {name: f"\x00{i}\x00" for i, name in enumerate(sorted(set(names), key=len, reverse=True)) if "." in name}
    for name, token in shielded.items():
        text = text.replace(name, token)
    pieces: list[str] = []
    for piece in _SENTENCE_RE.split(text):
        if pieces and _ABBREVIATION_RE.search(pieces[-1]):
            pieces[-1] += " " + piece
        else:
            pieces.append(piece)
    for name, token in shielded.items():
        pieces = [p.replace(token, name) for p in pieces]
    return [p.strip() for p in pieces if p.strip()]


def citation_problem(
    text: str,
    allowed: set[str],
    names: Iterable[str] = (),
    *,
    citation_re: "re.Pattern[str]" = _CITATION_RE,
    ref_re: "re.Pattern[str]" = _REF_RE,
    needs_citation: Callable[[str], bool] = lambda sentence: True,
) -> Optional[str]:
    """Why ``text`` may not be shown, or ``None``. Every sentence that
    ``needs_citation`` (by default, every sentence) must cite at least one
    reference, every citation must be in ``allowed``, and the words must meet
    FinShield's writing rules.

    The defaults are the case summary's rules: transaction and indicator
    references, every sentence cited. The analyst chat (``app.agent``) passes its
    own reference pattern and asks citations only of factual sentences."""
    parts = sentences(text, names)
    if not parts:
        return "empty"
    for sentence in parts:
        cited = [ref for group in citation_re.findall(sentence) for ref in ref_re.findall(group)]
        if not cited and needs_citation(sentence):
            return "uncited_claim"
        if any(ref not in allowed for ref in cited):
            return "unknown_reference"
    if writing_violation(citation_re.sub("", text)) is not None:
        return "writing_rule"
    return None


def case_names(entries: Sequence[CaseEntry]) -> set[str]:
    """Merchant and city names in the case, which may hold full stops."""
    return {e.transaction.merchant for e in entries} | {e.transaction.city for e in entries}


# --- Drafting -------------------------------------------------------------------------


def _when(ts: datetime) -> str:
    return f"{ts.day} {ts:%b %Y} at {ts:%H:%M} UTC"


def template_summary(case: Case, entries: Sequence[CaseEntry]) -> str:
    """The deterministic narrative: one sentence for the case, then one per
    flagged transaction in order, each citing what it states."""
    if not entries:
        return ""
    count = len(entries)
    all_refs = ", ".join(transaction_ref(e.transaction.transaction_id) for e in entries)
    first, last = entries[0].transaction.timestamp, entries[-1].transaction.timestamp
    noun = "transaction was" if count == 1 else "transactions were"
    span = f"on {_when(first)}" if count == 1 else f"between {_when(first)} and {_when(last)}"
    lines = [f"{count} {noun} flagged for review {span} [{all_refs}]."]
    for e in entries:
        t, a = e.transaction, e.assessment
        refs = [transaction_ref(t.transaction_id), *(i.reference for i in e.indicators)]
        labels = ", ".join(indicator_label(i.flag.rule) for i in e.indicators) or "no indicators"
        lines.append(
            f"On {_when(t.timestamp)}, {_money(t.amount)} at {t.merchant} ({category_label(t.category)}) "
            f"in {t.city}, {t.state} scored {a.risk_score:.1f} out of 100 "
            f"({a.risk_level.value} risk), with {labels} [{', '.join(refs)}]."
        )
    return " ".join(lines)


SUMMARY_MAX_TOKENS = 1200

_SYSTEM_PROMPT = """\
You draft case summaries for analysts at FinShield, a risk assessment service.
You are given a case: one customer's flagged transactions and the indicators
that fired on each. Write a short narrative, at most six sentences, that says
what happened in time order and which indicators support concern.

Rules you must follow:
- Use only the facts given. Do not add transactions, indicators, amounts, places
  or times that are not listed, and do not speculate about who was involved.
- End every sentence with the references it relies on, in square brackets,
  exactly as written in the facts: [Transaction 000123] or [Indicator 2], or
  several separated by commas: [Transaction 000123, Indicator 2]. A sentence
  without a reference will be rejected.
- Never say that a transaction is fraud or fraudulent, and never call anyone a
  fraudster or a scammer. Describe risk: "high risk", "flagged for review",
  "consistent with card-testing patterns".
- Never write identifiers with underscores. Use the labels you are given.
- Reply with the narrative only: no heading, no list, no preamble.
"""


def _prompt(case: Case, entries: Sequence[CaseEntry]) -> str:
    """Built only from the case's transactions and flags: no ground-truth labels."""
    lines = [f"{case_label(case.case_id)}. Flagged transactions, oldest first:"]
    for e in entries:
        t, a = e.transaction, e.assessment
        lines.append(
            f"- {transaction_ref(t.transaction_id)}: {_when(t.timestamp)}, {_money(t.amount)}, "
            f"{t.merchant} ({category_label(t.category)}), {t.city}, {t.state}. "
            f"Risk score {a.risk_score:.1f} out of 100, {a.risk_level.value} risk."
        )
        for i in e.indicators:
            lines.append(f"  - {i.reference}, {indicator_label(i.flag.rule)}: {i.flag.detail}")
    return "\n".join(lines)


def draft_summary(
    case: Case,
    entries: Sequence[CaseEntry],
    at: datetime,
    allow_model: bool = True,
    denied_reason: str = "rate_limited",
) -> CaseSummary:
    """A model draft that passes the citation check, or the template with the
    reason the model's draft was not used."""

    def template(reason: str) -> CaseSummary:
        return CaseSummary(text=template_summary(case, entries), source="template", fallback_reason=reason, updated_at=at)

    if not entries:
        return template("no_indicators")
    if not llm.is_configured():
        return template("no_api_key")
    if not allow_model:
        return template(denied_reason)
    client = llm.openai_client()
    if client is None:
        return template("model_unavailable")
    try:
        response = client.chat.completions.create(
            model=llm.model_name(),
            max_tokens=SUMMARY_MAX_TOKENS,
            messages=privacy.redact_messages([
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": _prompt(case, entries)},
            ])[0],  # personal details never reach the model
        )
        text = " ".join((response.choices[0].message.content or "").split())
    except Exception:  # The summary is never load-bearing.
        logger.warning("Case summary call failed for %s; using the template", case.case_id, exc_info=True)
        return template("model_unavailable")
    problem = citation_problem(text, references(entries), case_names(entries))
    if problem is not None:
        logger.warning("Case summary for %s failed the citation check (%s); using the template", case.case_id, problem)
        return template("model_rejected")
    return CaseSummary(text=text, source="model", updated_at=at)
