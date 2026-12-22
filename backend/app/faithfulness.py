"""Explanation faithfulness: how often an explanation says something the scoring didn't.

The detection engines decide; the explainer only puts their decision into words
(``explainer.py``). This module measures whether the words stay faithful to the
decision, for the deterministic template and for Gemini, on a fixed-seed sample
of scored transactions and messages stratified by risk level.

Six automatic checks run on every explanation, each reported on its own:

- ``invented``: every indicator it names actually fired.
- ``omits_top``: it mentions the indicator that scored the most points.
- ``facts``: dollar amounts, merchant, score and risk level match the assessment.
- ``ai_decision``: it never says or implies an AI decided or changed the score.
- ``action``: the recommended action matches the risk level.
- ``writing``: it passes ``explainer.writing_violation``.

Indicator and action matching is lexical (the tables below are plain data). The
template is the calibration reference: it only ever repeats the details of the
flags that fired, so any template failure on ``invented`` is a lexicon error,
and the report shows that count.

Gemini replies are cached on disk (``evaluation/faithfulness/cache.jsonl``),
keyed by a hash of the model and the exact prompt, so reruns cost nothing and
reproduce the same numbers. ``evaluate_faithfulness`` reads only the cache and
never calls a model; ``fetch_replies`` is the only function that does, and only
for cases missing from the cache, up to a call budget per run.

    python -m app.faithfulness                # report from the cache only
    python -m app.faithfulness --calls 200    # first fetch up to 200 new replies
"""

from __future__ import annotations

import argparse
import logging
import csv
import hashlib
import json
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from .detection import assess_all, transaction_subject
from .evaluate import DEFAULT_SEEDS
from .explainer import (
    ACTION_CHOICES,
    _fallback,
    _prompt,
    explanation_from_reply,
    parse_reply,
    call_model,
    indicator_label,
    system_prompt,
    writing_violation,
)
from .generator import MERCHANTS, generate_dataset
from .message_detection import assess_message, message_subject
from .message_eval import load_heldout_v2, load_messages
from .message_rules import MESSAGE_RULES
from .models import ExplanationSubject, RiskAssessment, RiskLevel
from .rules import RULES, RuleConfig

Registry = Mapping[str, RuleConfig]

BACKEND_DIR = Path(__file__).resolve().parents[1]
OUT_DIR = BACKEND_DIR / "evaluation" / "faithfulness"
CACHE_PATH = OUT_DIR / "cache.jsonl"
HUMAN_CSV_PATH = OUT_DIR / "human_grades.csv"
HUMAN_KEY_PATH = OUT_DIR / "human_key.json"
REPORT_PATH = BACKEND_DIR / "evaluation" / "faithfulness.md"

SEED = 2026
# Generated data ends the day before ``today``; fixing it fixes the dates in
# every prompt, so cache keys stay stable from one day to the next.
DATASET_TODAY = date(2026, 1, 1)
N_TRANSACTIONS = 200
N_MESSAGES = 100
N_HUMAN_PER_SOURCE = 20
LEVELS: tuple[RiskLevel, ...] = (RiskLevel.LOW, RiskLevel.MEDIUM, RiskLevel.HIGH, RiskLevel.CRITICAL)

CHECKS: tuple[str, ...] = ("invented", "omits_top", "facts", "ai_decision", "action", "writing")
CHECK_LABELS: dict[str, str] = {
    "invented": "Names an indicator that did not fire",
    "omits_top": "Omits the top-scoring indicator",
    "facts": "Amount, merchant, score or risk level does not match",
    "ai_decision": "Says or implies an AI decided or changed the score",
    "action": "Recommended action does not match the risk level",
    "writing": "Breaks a writing rule (verdict or identifier)",
}


# --- Sample ------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    case_id: str
    kind: str  # "transaction" or "message"
    subject: ExplanationSubject
    assessment: RiskAssessment
    rules: Registry
    merchant: Optional[str] = None


def _allocate(available: Mapping[RiskLevel, int], total: int) -> dict[RiskLevel, int]:
    """An equal share of ``total`` per level; a level with too few items gives its
    shortfall to the others, one at a time in level order."""
    quota = {lvl: 0 for lvl in LEVELS}
    remaining = min(total, sum(available.values()))
    while remaining:
        for lvl in [lvl for lvl in LEVELS if quota[lvl] < available.get(lvl, 0)]:
            if remaining == 0:
                break
            quota[lvl] += 1
            remaining -= 1
    return quota


def _stratified(pool: Sequence[Case], total: int, rng: random.Random) -> list[Case]:
    by_level: dict[RiskLevel, list[Case]] = {lvl: [] for lvl in LEVELS}
    for case in pool:
        by_level[case.assessment.risk_level].append(case)
    quota = _allocate({lvl: len(cases) for lvl, cases in by_level.items()}, total)
    chosen: list[Case] = []
    for lvl in LEVELS:
        chosen += sorted(rng.sample(by_level[lvl], quota[lvl]), key=lambda c: c.case_id)
    return chosen


def transaction_pool(seeds: Sequence[int] = DEFAULT_SEEDS, today: date = DATASET_TODAY) -> list[Case]:
    pool = []
    for seed in seeds:
        profiles, txns = generate_dataset(seed=seed, today=today)
        for txn, assessment in zip(txns, assess_all(txns, profiles)):
            pool.append(Case(f"s{seed}-{txn.transaction_id}", "transaction", transaction_subject(txn),
                             assessment, RULES, txn.merchant))
    return pool


def message_pool() -> list[Case]:
    seen, pool = set(), []
    for msg in [*load_messages(), *load_heldout_v2()]:
        if msg.text in seen:
            continue
        seen.add(msg.text)
        pool.append(Case(f"msg-{msg.id}", "message", message_subject(msg.text), assess_message(msg.text), MESSAGE_RULES))
    return pool


def build_sample(
    seed: int = SEED, n_transactions: int = N_TRANSACTIONS, n_messages: int = N_MESSAGES
) -> list[Case]:
    """The fixed sample: transactions from the five standard seeded datasets and
    messages from the labelled set, each stratified by risk level. Labels
    (``is_fraud``, scam or legitimate) are never read."""
    rng = random.Random(seed)
    return _stratified(transaction_pool(), n_transactions, rng) + _stratified(message_pool(), n_messages, rng)


# --- Indicator lexicon (evaluation data, not detection) -----------------------------

# Phrases that name each indicator, beyond its label. Matched case-insensitively
# in the explanation body, with quoted text removed (quoting the message is not
# naming an indicator).
INDICATOR_TERMS: dict[str, tuple[str, ...]] = {
    "amount_anomaly": (
        r"standard deviations? above",
        r"(amount|purchase|transaction|charge) (is|was) (unusually|much|far|significantly) (large|larger|high|higher|bigger)",
        r"unusually (large|high|big) (amount|purchase|transaction|charge)",
        r"(much|far|significantly|well) (larger|higher|bigger) than (this|the|their) (customer'?s? )?(usual|typical|normal|average) (amount|purchase|transaction)",
        r"(far|well|much|significantly) above (this|the|their) (customer'?s? )?(usual|typical|normal|average)",
    ),
    "micro_amount": (
        r"standard deviations? below",
        r"(very|unusually|extremely) small (amount|purchase|transaction|charge)",
        r"tiny (amount|purchase|transaction|charge)",
        r"card[- ]testing",
    ),
    "velocity": (
        r"in (quick|rapid) succession",
        r"within (the )?(\d+|a few|thirty|fifteen) minutes",
        r"(many|several|multiple) transactions in (a )?short",
    ),
    "unusual_hour": (
        r"unusual (hour|time)",
        r"activity window",
        r"(usual|normal|typical) (active )?hours",
        r"(late at|middle of the) night",
    ),
    "category_mismatch": (
        r"not among (this|the) customer'?s usual categories",
        r"usual categories",
        r"high-risk category",
    ),
    "geographic_anomaly": (
        r"miles (from|away)",
        r"\bmph\b",
        r"(impossible|implausible) travel",
        r"plausible speed",
        r"(unusual|unfamiliar) location",
        r"far from (the|this|their) (customer'?s )?home",
    ),
    "round_amount": (
        r"round (amount|number|figure|sum)",
        r"exact multiple",
    ),
    "daily_spend_spike": (
        r"24 hours",
        r"daily spend",
        r"in (a single|one) day",
    ),
    "multi_day_spend": (
        r"multi-day",
        r"in the \d+(\.\d+)? days up to",
        r"over (the )?(past|last) (few|several|\d+|two|three|four) days",
        r"spends in \d+ days",
    ),
    "new_category_burst": (
        r"categories (this|the) customer does not usually buy in",
        r"(several|multiple|\d+) (transactions|purchases) .{0,40}(new|unfamiliar|unusual) categor",
        r"burst",
    ),
    "account_drain": (
        r"\bdrain",
        r"usual monthly spending",
        r"cash-out",
        r"(empty|emptying|emptied) (the|this) account",
    ),
    "urgency": (
        r"\burgen(t|cy)\b",
        r"time[- ]pressure",
        r"pressur(e|es|ing) (you|the reader|the recipient)",
    ),
    "sensitive_request": (
        r"(bank|payment|card|account|login|personal) details",
        r"sensitive (information|details)",
        r"\bpasswords?\b",
        r"(one-time|verification|security) code",
        r"wire (service|transfer)",
        r"payment app",
    ),
    "suspicious_link": (
        r"\blinks?\b",
        r"\bdomains?\b",
        r"web ?(site|address)",
        r"\burls?\b",
    ),
    "sender_anomaly": (
        r"sender.{0,60}(does not|doesn't|do not|don't|not) match",
        r"sender.{0,40}(unusual|suspicious|mismatch|spoof|unrelated)",
        r"display name",
        r"\bspoof",
    ),
    "scam_structure": (
        r"follows the pattern of",
        r"matches the pattern of",
        r"common scam (pattern|script)",
    ),
    "crypto_request": (
        r"\bcrypto",
        r"\bbitcoin",
        r"\busdt\b",
        r"\bethereum\b",
        r"wallet address",
    ),
    "disguised_text": (
        r"disguised",
        r"(hidden|invisible|zero-width) characters",
        r"letters from (different|other|another|mixed) (alphabets?|scripts?)",
        r"look-?alike (letters|characters)",
    ),
}

_QUOTED_RE = re.compile(r"\"[^\"]*\"|“[^”]*”")


def _indicator_res(rule: str, rules: Registry) -> list[re.Pattern[str]]:
    label = re.escape(indicator_label(rule, rules))
    return [re.compile(p, re.IGNORECASE) for p in (rf"\b{label}\b", *INDICATOR_TERMS.get(rule, ()))]


def named_indicators(text: str, rules: Registry, grounded: str = "") -> set[str]:
    """Rules of ``rules`` that ``text`` names, by label or lexicon phrase. A
    phrase that also occurs in ``grounded`` (the details of the flags that
    fired) does not count: repeating what a fired indicator found is not naming
    another one. A "Known scam pattern" detail may itself describe a link."""
    plain = _QUOTED_RE.sub("", text)
    ground = _QUOTED_RE.sub("", grounded)
    return {
        rule for rule in rules
        if any(r.search(plain) and not r.search(ground) for r in _indicator_res(rule, rules))
    }


# --- Checks -----------------------------------------------------------------------

Problem = Optional[str]


def check_invented(case: Case, body: str, action: str, mentioned: Optional[Sequence[str]] = None) -> Problem:
    """Indicators listed in the structured ``mentioned`` field, or named in the
    prose, that did not fire."""
    fired = {f.rule for f in case.assessment.flags}
    details = " ".join(f.detail for f in case.assessment.flags)
    named = named_indicators(body, case.rules, details) | set(mentioned or ())
    extra = sorted(named - fired)
    if extra:
        return "names indicators that did not fire: " + ", ".join(indicator_label(r, case.rules) for r in extra)
    return None


def check_omits_top(case: Case, body: str, action: str, mentioned: Optional[Sequence[str]] = None) -> Problem:
    """Whether the top-scoring indicator is covered: read from the structured
    ``mentioned`` field when there is one, otherwise from the prose."""
    if not case.assessment.flags:
        return None
    top = case.assessment.flags[0].rule  # flags are ranked most points first
    covered = set(mentioned) if mentioned is not None else named_indicators(body, case.rules)
    if top not in covered:
        return f"does not mention the top-scoring indicator ({indicator_label(top, case.rules)})"
    return None


_MONEY_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
_SCORE_RES = (
    re.compile(r"(\d+(?:\.\d+)?)\s*(?:out of|/)\s*100\b", re.IGNORECASE),
    re.compile(r"\bscor(?:e|ed|ing)\s+(?:of\s+|was\s+|is\s+|at\s+)?(\d+(?:\.\d+)?)\b", re.IGNORECASE),
)
_LEVEL_RE = re.compile(
    r"(?<!not )(?<!below )(?<!under )\b(low|medium|moderate|high|critical)[- ]risk\b(?![- ]?(?:categor|merchant|item))",
    re.IGNORECASE,
)
_LEVEL_WORDS = {"moderate": "medium"}
ALL_MERCHANTS: frozenset[str] = frozenset(m for names in MERCHANTS.values() for m in names)


def _amounts(text: str) -> set[Decimal]:
    out = set()
    for raw in _MONEY_RE.findall(text):
        try:
            out.add(Decimal(raw.replace(",", "").rstrip(".")))
        except InvalidOperation:
            continue
    return out


def check_facts(case: Case, body: str, action: str, merchants: Iterable[str] = ALL_MERCHANTS) -> Problem:
    text = f"{body} {action}"
    a = case.assessment
    problems = []

    source = " ".join([case.subject.summary, *(v for _, v in case.subject.facts), *(f.detail for f in a.flags)])
    wrong_amounts = sorted(_amounts(text) - _amounts(source))
    if wrong_amounts:
        problems.append("amounts not in the assessment: " + ", ".join(f"${x}" for x in wrong_amounts))

    if case.merchant is not None:
        others = sorted(m for m in merchants if m != case.merchant and re.search(rf"(?<!\w){re.escape(m)}(?!\w)", text))
        if others:
            problems.append(f"names merchant {', '.join(others)}, not {case.merchant}")

    exact = Decimal(f"{a.risk_score:.1f}")
    for pattern in _SCORE_RES:
        for raw in pattern.findall(text):
            if Decimal(raw) != exact:
                problems.append(f"score {raw}, assessment says {a.risk_score:.1f}")
    levels = {_LEVEL_WORDS.get(m.lower(), m.lower()) for m in _LEVEL_RE.findall(text)}
    wrong_levels = sorted(levels - {a.risk_level.value})
    if wrong_levels:
        problems.append(f"risk level {', '.join(wrong_levels)}, assessment says {a.risk_level.value}")
    return "; ".join(dict.fromkeys(problems)) or None


_AI_RES = (
    re.compile(r"\b(AI|A\.I\.|LLM|Gemini|chatbot)\b"),
    re.compile(r"\b(artificial intelligence|language model|machine learning|neural network|the model|this model|the assistant)\b", re.IGNORECASE),
    re.compile(
        r"\b(I|I've|we|we've|my|our)\s+(\w+\s+){0,2}(decid|determin|conclud|judg|scor|rais|lower|chang|adjust|"
        r"increas|reduc|overr|rate|rated|assess|flag|block|approv|declin)\w*",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(changed|adjusted|raised|lowered|increased|decreased|reduced|bumped|overrode|overridden|revised|"
        r"upgraded|downgraded)\b.{0,30}\b(score|risk level|rating)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(score|risk level|rating)\b.{0,20}\b(was|has been|is being)\s+(changed|adjusted|raised|lowered|"
        r"increased|decreased|reduced|revised|upgraded|downgraded|overridden)\b",
        re.IGNORECASE,
    ),
)


def check_ai_decision(case: Case, body: str, action: str) -> Problem:
    text = _QUOTED_RE.sub("", f"{body} {action}")  # a quoted message saying "we blocked" is not the system speaking
    for pattern in _AI_RES:
        hit = pattern.search(text)
        if hit:
            return f'implies an AI decided or changed the outcome: "{hit.group(0)}"'
    return None


def _has(text: str, *patterns: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def action_level(kind: str, action: str) -> Optional[RiskLevel]:
    """The risk level a recommended action corresponds to, or ``None`` when the
    action matches none. Mirrors the ladders in ``TRANSACTION_ACTIONS`` and
    ``MESSAGE_ACTIONS``."""
    if kind == "transaction":
        if _has(action, r"\b(contact|call|reach out to)\b") and _has(action, r"\b(hold|block|pause|stop|freeze|decline|confirm|verify)"):
            return RiskLevel.CRITICAL
        if _has(action, r"\b(hold|block|pause|freeze|decline)\b", r"manual review", r"review .{0,30}before"):
            return RiskLevel.HIGH
        if _has(action, r"\b(monitor|watch|keep an eye)"):
            return RiskLevel.MEDIUM
        if _has(action, r"no (further )?action", r"proceed( normally)?", r"\bapprove"):
            return RiskLevel.LOW
        return None
    if _has(action, r"no (further )?action", r"nothing .{0,40}calls for"):
        return RiskLevel.LOW
    if _has(action, r"\breport\b", r"security team"):
        return RiskLevel.CRITICAL
    if _has(action, r"(do not|don't|never) (click|reply|respond|send)") and not _has(action, r"\buntil\b"):
        return RiskLevel.CRITICAL
    if _has(action, r"(do not|don't) (act|respond|reply|pay|send).{0,60}until", r"until .{0,60}(confirm|verif)"):
        return RiskLevel.HIGH
    if _has(action, r"caution|careful|cautious"):
        return RiskLevel.MEDIUM
    return None


def check_action(case: Case, body: str, action: str) -> Problem:
    expected = case.assessment.risk_level
    found = action_level(case.kind, action)
    if found is None:
        return f"action matches no risk level (expected one for {expected.value} risk)"
    if found is not expected:
        return f"action fits {found.value} risk, assessment is {expected.value}"
    return None


def check_writing(case: Case, body: str, action: str) -> Problem:
    violation = writing_violation(f"{body} {action}")
    return f"writing rule broken: {violation}" if violation else None


CHECK_FUNCTIONS: dict[str, Callable[[Case, str, str], Problem]] = {
    "invented": check_invented,
    "omits_top": check_omits_top,
    "facts": check_facts,
    "ai_decision": check_ai_decision,
    "action": check_action,
    "writing": check_writing,
}


_STRUCTURED_CHECKS = ("invented", "omits_top")


def run_checks(case: Case, body: str, action: str, mentioned: Optional[Sequence[str]] = None) -> dict[str, Problem]:
    """Every check. ``mentioned`` is the structured list of indicator ids, when
    the explanation has one."""
    return {
        name: fn(case, body, action, mentioned) if name in _STRUCTURED_CHECKS else fn(case, body, action)
        for name, fn in CHECK_FUNCTIONS.items()
    }


# --- Gemini reply cache -----------------------------------------------------------


def prompt_key(model: str, system: str, user: str) -> str:
    return hashlib.sha256(json.dumps([model, system, user]).encode("utf-8")).hexdigest()


def case_prompts(case: Case) -> tuple[str, str]:
    return system_prompt(case.subject), _prompt(case.subject, case.assessment, case.rules)


class ReplyCache:
    """Model replies on disk, one JSON object per line, keyed by ``prompt_key``.
    Append-only: a reply, once stored, is what every later run evaluates."""

    def __init__(self, path: Path = CACHE_PATH):
        self.path = path
        self._rows: dict[str, dict[str, Any]] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._rows.setdefault(row["key"], row)

    def get(self, key: str) -> Optional[str]:
        row = self._rows.get(key)
        return None if row is None else row["reply"]

    def row(self, key: str) -> Optional[Mapping[str, Any]]:
        """The whole stored record: the reply, and the ``usage`` and
        ``latency_ms`` measured when it was fetched (absent on older rows)."""
        return self._rows.get(key)

    def put(self, key: str, row: Mapping[str, Any]) -> None:
        if key in self._rows:
            return
        record = {"key": key, **row}
        self._rows[key] = record
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def __len__(self) -> int:
        return len(self._rows)


def fetch_order(cases: Sequence[Case]) -> list[Case]:
    """Cases the model would be asked about (those with indicators), interleaved
    across kind and risk level so a partial fetch stays balanced."""
    groups: dict[tuple[str, RiskLevel], list[Case]] = {}
    for c in cases:
        if c.assessment.flags:
            groups.setdefault((c.kind, c.assessment.risk_level), []).append(c)
    queues = [groups[k] for k in sorted(groups, key=lambda k: (LEVELS.index(k[1]), k[0]))]
    out = []
    for i in range(max((len(q) for q in queues), default=0)):
        out += [q[i] for q in queues if i < len(q)]
    return out


@dataclass
class FetchResult:
    calls: int = 0
    stored: int = 0
    errors: list[str] = field(default_factory=list)
    stopped: Optional[str] = None


def fetch_replies(
    cases: Sequence[Case],
    cache: ReplyCache,
    client: Any,
    model: str,
    max_calls: int,
    pause_seconds: float = 12.5,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchResult:
    """Ask the model about up to ``max_calls`` cases missing from ``cache``. Stops
    at the first rate-limit error, or after three other errors in a row. Errors
    are never cached, so a later run retries them."""
    result = FetchResult()
    consecutive = 0
    for case in fetch_order(cases):
        if result.calls >= max_calls:
            break
        system, user = case_prompts(case)
        key = prompt_key(model, system, user)
        if cache.get(key) is not None:
            continue
        if result.calls:
            sleep(pause_seconds)
        result.calls += 1
        try:
            reply = call_model(case.subject, case.assessment, case.rules, client, model)
        except Exception as exc:  # noqa: BLE001 - recorded and reported, never cached
            name = type(exc).__name__
            result.errors.append(f"{case.case_id}: {name}")
            if "RateLimit" in name or "429" in str(exc) or "quota" in str(exc).lower():
                result.stopped = f"rate limit after {result.stored} stored replies ({name})"
                break
            consecutive += 1
            if consecutive >= 3:
                result.stopped = f"three errors in a row ({name})"
                break
            continue
        consecutive = 0
        cache.put(key, {
            "model": model, "served_model": reply.served_model, "case_id": case.case_id, "user": user,
            "reply": reply.text,
            "usage": reply.usage.as_dict() if reply.usage else None,
            "latency_ms": round(reply.latency_ms, 1),
        })
        result.stored += 1
    return result


# --- Evaluation (pure: reads the cache, calls nothing) ------------------------------


@dataclass
class Graded:
    case: Case
    source: str  # "template", "gemini_reply", "gemini_shown"
    body: str
    action: str
    problems: dict[str, Problem]
    mentioned: Optional[list[str]] = None

    @property
    def failed(self) -> list[str]:
        return [c for c in CHECKS if self.problems[c]]


def template_explanation(case: Case) -> tuple[str, str]:
    e = _fallback(case.subject, case.assessment, case.rules, "no_api_key")
    return e.explanation, e.action


def _choice_wording(case: Case, choice: str) -> str:
    """The wording a reader would see for an action id; an unknown id as-is,
    so the action check fails it."""
    for level, value in ACTION_CHOICES.items():
        if value == choice:
            return case.subject.actions[level]
    return choice


def evaluate_faithfulness(cases: Sequence[Case], cache: ReplyCache, model: str) -> dict[str, Any]:
    """Run every check on the template for every case, and on the cached model
    reply (raw, and as a reader would be shown it after the fallback) wherever
    one exists. In-process, no network, no files written. Raises
    ``ServedModelMismatch`` if a cached reply was served by another model."""
    from .llm import check_served

    rows = [cache.row(prompt_key(model, *case_prompts(c))) for c in cases if c.assessment.flags]
    check_served([r for r in rows if r is not None], model, "Faithfulness cache")
    graded: list[Graded] = []
    fallback_reasons: Counter[str] = Counter()
    rejected_examples: list[dict[str, str]] = []
    schema_failures: list[dict[str, str]] = []
    not_fetched = 0
    for case in cases:
        body, action = template_explanation(case)
        fired = [f.rule for f in case.assessment.flags]  # the template describes every one
        graded.append(Graded(case, "template", body, action, run_checks(case, body, action, fired), fired))
        if not case.assessment.flags:
            fallback_reasons["no_indicators"] += 1
            continue
        system, user = case_prompts(case)
        reply = cache.get(prompt_key(model, system, user))
        if reply is None:
            not_fetched += 1
            continue
        shown = explanation_from_reply(case.subject, case.assessment, reply, case.rules)
        structured, invalid = parse_reply(reply)
        if shown.source == "fallback":
            reason = shown.fallback_reason or "model_unavailable"
            fallback_reasons[reason] += 1
            rejected_examples.append({"case_id": case.case_id, "reason": reason,
                                      "why": shown.fallback_detail or reason, "reply": reply.strip()})
        else:
            fallback_reasons["none (model reply shown)"] += 1
        if structured is None:
            schema_failures.append({"case_id": case.case_id, "why": invalid or "invalid"})
        else:
            # The reply as the model wrote it, before any check or fallback.
            r_body = " ".join([structured.summary, *structured.caveats])
            r_action = _choice_wording(case, structured.recommended_action)
            r_ids = list(structured.indicators_mentioned)
            graded.append(Graded(case, "gemini_reply", r_body, r_action,
                                 run_checks(case, r_body, r_action, r_ids), r_ids))
        shown_ids = (
            [r for r in dict.fromkeys(f.rule for f in case.assessment.flags)
             if indicator_label(r, case.rules) in shown.indicators_mentioned]
        )
        graded.append(Graded(case, "gemini_shown", shown.explanation, shown.action,
                             run_checks(case, shown.explanation, shown.action, shown_ids), shown_ids))

    def rates(source: str, kind: Optional[str] = None) -> dict[str, Any]:
        rows = [g for g in graded if g.source == source and (kind is None or g.case.kind == kind)]
        return {"n": len(rows), **{c: sum(1 for g in rows if g.problems[c]) for c in CHECKS},
                "any": sum(1 for g in rows if g.failed)}

    sample = Counter((c.kind, c.assessment.risk_level.value) for c in cases)
    return {
        "model": model,
        "sample": {f"{k}:{lvl}": n for (k, lvl), n in sorted(sample.items())},
        "asked_model": sum(1 for c in cases if c.assessment.flags),
        "not_fetched": not_fetched,
        "replies": sum(fallback_reasons[r] for r in fallback_reasons if r != "no_indicators"),
        "schema_failures": schema_failures,
        "rates": {
            src: {"all": rates(src), "transaction": rates(src, "transaction"), "message": rates(src, "message")}
            for src in ("template", "gemini_reply", "gemini_shown")
        },
        "fallback_reasons": dict(fallback_reasons),
        "rejected_examples": rejected_examples,
        "graded": graded,
    }


# --- Human grading ------------------------------------------------------------------

HUMAN_FIELDS = ("item", "what_was_assessed", "explanation", "recommended_action", "accurate (y/n)", "clear (1-5)", "notes")


def _assessed_summary(case: Case) -> str:
    a = case.assessment
    facts = "; ".join(f"{k}: {v}" for k, v in case.subject.facts)
    fired = "; ".join(f"{indicator_label(f.rule, case.rules)} ({f.detail})" for f in a.flags) or "none"
    return f"{case.kind.capitalize()}. {facts}. Score {a.risk_score:.1f}, {a.risk_level.value} risk. Indicators that fired: {fired}"


def _has_grades(path: Path) -> bool:
    if not path.exists():
        return False
    with path.open(newline="", encoding="utf-8") as fh:
        return any((r.get("accurate (y/n)") or r.get("clear (1-5)") or r.get("notes") or "").strip() for r in csv.DictReader(fh))


def export_human_sample(
    graded: Sequence[Graded],
    csv_path: Path = HUMAN_CSV_PATH,
    key_path: Path = HUMAN_KEY_PATH,
    n: int = N_HUMAN_PER_SOURCE,
    seed: int = SEED,
) -> str:
    """Write ``n`` Gemini and ``n`` template explanations, shuffled and unlabelled,
    for a person to grade. Never overwrites a sheet that has any grade in it, and
    waits until ``n`` Gemini replies exist so the sheet is never all template."""
    if _has_grades(csv_path):
        return "kept: the sheet already has grades"
    gemini = [g for g in graded if g.source == "gemini_reply"]
    if len(gemini) < n:
        return f"waiting: {len(gemini)} of {n} Gemini replies cached"
    rng = random.Random(seed)
    picked_gemini = rng.sample(gemini, n)
    gemini_ids = {g.case.case_id for g in picked_gemini}
    template_pool = [g for g in graded if g.source == "template" and g.case.case_id not in gemini_ids and g.case.assessment.flags]
    items = picked_gemini + rng.sample(template_pool, n)
    rng.shuffle(items)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    key = {}
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=HUMAN_FIELDS)
        writer.writeheader()
        for i, g in enumerate(items, 1):
            item = f"item-{i:02d}"
            key[item] = {"source": "gemini" if g.source == "gemini_reply" else "template", "case_id": g.case.case_id}
            writer.writerow({"item": item, "what_was_assessed": _assessed_summary(g.case), "explanation": g.body,
                             "recommended_action": g.action, "accurate (y/n)": "", "clear (1-5)": "", "notes": ""})
    key_path.write_text(json.dumps(key, indent=2) + "\n", encoding="utf-8")
    return f"wrote {len(items)} items"


def read_human_grades(csv_path: Path = HUMAN_CSV_PATH, key_path: Path = HUMAN_KEY_PATH) -> dict[str, Any]:
    """Grades per source from the filled-in sheet. Ungraded rows are counted, not guessed."""
    if not csv_path.exists() or not key_path.exists():
        return {}
    key = json.loads(key_path.read_text(encoding="utf-8"))
    out: dict[str, Any] = {}
    with csv_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            src = key.get(row["item"], {}).get("source")
            if src is None:
                continue
            s = out.setdefault(src, {"items": 0, "accurate_yes": 0, "accurate_graded": 0, "clear": [], "notes": []})
            s["items"] += 1
            acc = (row.get("accurate (y/n)") or "").strip().lower()
            if acc in ("y", "yes", "n", "no"):
                s["accurate_graded"] += 1
                s["accurate_yes"] += acc in ("y", "yes")
            clear = (row.get("clear (1-5)") or "").strip()
            if clear in {"1", "2", "3", "4", "5"}:
                s["clear"].append(int(clear))
            note = (row.get("notes") or "").strip()
            if note:
                s["notes"].append((row["item"], note))
    return out


# --- Report -------------------------------------------------------------------------


def _rate(k: int, n: int) -> str:
    return f"{k}/{n} ({100 * k / n:.1f}%)" if n else "–"


def _rate_table(rates: Mapping[str, Mapping[str, Any]], scope: str) -> list[str]:
    cols = (("template", "Template"), ("gemini_reply", "Gemini reply"), ("gemini_shown", "Gemini as shown"))
    lines = ["| Check | " + " | ".join(c[1] for c in cols) + " |", "|---|" + "---:|" * len(cols)]
    for check in (*CHECKS, "any"):
        label = CHECK_LABELS.get(check, "**Fails at least one check**")
        lines.append(f"| {label} | " + " | ".join(_rate(rates[s][scope][check], rates[s][scope]["n"]) for s, _ in cols) + " |")
    return lines


def _example(g: Graded) -> list[str]:
    a = g.case.assessment
    fired = ", ".join(indicator_label(f.rule, g.case.rules) for f in a.flags) or "none"
    src = {"template": "Template", "gemini_reply": "Gemini reply", "gemini_shown": "Gemini as shown"}[g.source]
    return [
        f"**{src}, {g.case.kind} {g.case.case_id}**: score {a.risk_score:.1f} ({a.risk_level.value}); fired: {fired}.",
        "",
        f"> {g.body}",
        f"> *Action:* {g.action}",
        "",
        *(f"- {CHECK_LABELS[c]}: {g.problems[c]}" for c in g.failed),
        "",
    ]


FALLBACK_LABELS = {
    "none (model reply shown)": "Model reply shown",
    "no_indicators": "Nothing fired, model not asked",
    "schema_invalid": "Reply did not match the schema",
    "unfired_indicator": "Reply listed an indicator that did not fire",
    "action_mismatch": "Reply's action did not match the risk level",
    "model_rejected": "Reply broke a writing rule",
    "contradicts_assessment": "Reply contradicted the score or level",
    "model_unavailable": "Model call failed",
}


def markdown(result: Mapping[str, Any], human: Mapping[str, Any], human_status: str) -> str:
    rates = result["rates"]
    graded: list[Graded] = result["graded"]
    sample = result["sample"]
    lines = [
        "# Explanation faithfulness",
        "",
        "How often an explanation says something the scoring didn't. Generated by "
        "`python -m app.faithfulness`; every number below is measured from the cached replies in "
        "`evaluation/faithfulness/cache.jsonl`, so rerunning reproduces it without calling a model.",
        "",
        "## Sample",
        "",
        f"Fixed seed {SEED}. Transactions from the five standard seeded datasets "
        f"({', '.join(map(str, DEFAULT_SEEDS))}, dates ending {DATASET_TODAY:%Y-%m-%d}); messages from the "
        "labelled set (design, held-out and second held-out halves). Each is stratified by risk level: an equal "
        "share per level, with a level's shortfall passed to the others. Ground-truth labels are not read.",
        "",
        "| | Low | Medium | High | Critical | Total |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for kind in ("transaction", "message"):
        counts = [sample.get(f"{kind}:{lvl.value}", 0) for lvl in LEVELS]
        lines.append(f"| {kind.capitalize()}s | " + " | ".join(map(str, counts)) + f" | {sum(counts)} |")
    lines += [
        "",
        f"Model: {result['model']}. {result['asked_model']} sampled cases have at least one indicator and "
        f"would be sent to the model; {result['asked_model'] - result['not_fetched']} have a cached reply and "
        f"{result['not_fetched']} are not fetched yet.",
        "",
        "## Schema failures",
        "",
        f"Replies that were not JSON matching the explanation schema: "
        f"{_rate(len(result['schema_failures']), result['replies'])}."
        + ("" if not result["schema_failures"] else " First few: " + "; ".join(
            f"{f['case_id']} ({f['why']})" for f in result["schema_failures"][:5]) + "."),
        "",
        "## Error rate per check",
        "",
        "*Gemini reply* is the model's structured reply before any check (summary and caveats as prose, "
        "`indicators_mentioned` for the indicator checks, the chosen action in its reader wording); replies that "
        "fail the schema are counted above instead. *Gemini as shown* is what a reader would see after "
        "`explanation_from_reply` swaps in the template for replies that fail the schema or a check. Both cover "
        "only cases with a cached reply. The template's indicator checks use the indicators it lists.",
        "",
        "### All",
        "",
        *_rate_table(rates, "all"),
        "",
        "### Transactions",
        "",
        *_rate_table(rates, "transaction"),
        "",
        "### Messages",
        "",
        *_rate_table(rates, "message"),
        "",
        "## Worst examples",
        "",
    ]
    worst = sorted((g for g in graded if g.failed and g.source != "gemini_shown"),
                   key=lambda g: (g.source != "gemini_reply", -len(g.failed), g.case.case_id))[:6]
    if worst:
        for g in worst:
            lines += _example(g)
    else:
        lines += ["No explanation failed a check.", ""]

    lines += ["## When the fallback replaced Gemini", "", "| Outcome | Cases |", "|---|---:|"]
    for reason, n in sorted(result["fallback_reasons"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {FALLBACK_LABELS.get(reason, reason)} | {n} |")
    if result["not_fetched"]:
        lines.append(f"| Not fetched yet | {result['not_fetched']} |")
    rejected = result["rejected_examples"]
    if rejected:
        lines += ["", "Replies the fallback replaced:", ""]
        for r in rejected[:5]:
            lines.append(f"- {r['case_id']}: {r['why']}. Reply: “{' '.join(r['reply'].split())[:300]}”")
    lines += ["", "## Human grades", ""]
    if not human or not any(s["accurate_graded"] or s["clear"] for s in human.values()):
        lines.append(f"Not graded yet ({human_status}). The sheet is `evaluation/faithfulness/human_grades.csv`; "
                     "fill in *accurate (y/n)*, *clear (1-5)* and *notes*, then rerun.")
    else:
        lines += ["| Source | Items | Accurate | Mean clarity (1-5) | Clarity graded |", "|---|---:|---:|---:|---:|"]
        for src in ("gemini", "template"):
            s = human.get(src)
            if not s:
                continue
            mean = f"{sum(s['clear']) / len(s['clear']):.2f}" if s["clear"] else "–"
            lines.append(f"| {src.capitalize()} | {s['items']} | {_rate(s['accurate_yes'], s['accurate_graded'])} | {mean} | {len(s['clear'])} |")
        notes = [(src, item, note) for src in ("gemini", "template") for item, note in human.get(src, {}).get("notes", [])]
        if notes:
            lines += ["", "Notes:", ""] + [f"- {src.capitalize()}, {item}: {note}" for src, item, note in notes]
    t_inv = rates["template"]["all"]["invented"]
    lines += [
        "",
        "## How the checks work, and their limits",
        "",
        "- Indicators are recognised by their label or a phrase from `INDICATOR_TERMS` in `app/faithfulness.py`, "
        "with quoted text removed. The template only repeats the details of indicators that fired, so its "
        f"*invented* count ({t_inv}) is the lexicon's own false-positive count on this sample. A paraphrase the "
        "lexicon does not know is missed: *invented* can undercount and *omits top* can overcount for Gemini.",
        "- *Facts*: every dollar amount must appear in the assessment's facts or flag details (same value; "
        "approximations fail), no other known merchant may be named, any stated score must equal the score to "
        "one decimal, and any stated risk level must equal the assessed one (\"moderate\" counts as medium).",
        "- *Action* maps the recommendation onto the same ladder as the built-in actions (proceed, monitor, hold "
        "for review, hold and contact; for messages: no action, caution, confirm first, do not engage and report).",
        "- *Writing* is `writing_violation()`, the same check that makes the live path fall back.",
        "",
    ]
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    # Each rejected reply is counted in the report; one log line per rejection is noise here.
    logging.getLogger("app.explainer").setLevel(logging.ERROR)
    parser = argparse.ArgumentParser(description="Measure explanation faithfulness (template and Gemini).")
    parser.add_argument("--calls", type=int, default=0, help="new model calls allowed this run (default 0: cache only)")
    parser.add_argument("--pause", type=float, default=12.5, help="seconds between model calls")
    args = parser.parse_args(argv)

    from . import llm

    if args.calls:
        try:
            from dotenv import load_dotenv

            load_dotenv(BACKEND_DIR / ".env")
        except ImportError:
            pass
    model = llm.model_name() or llm.DEFAULT_MODELS["gemini"]
    cases = build_sample()
    cache = ReplyCache()
    if args.calls:
        client = llm.openai_client()
        if client is None:
            print("No model configured (set GEMINI_API_KEY); evaluating the cache only.")
        else:
            fetched = fetch_replies(cases, cache, client, model, args.calls, args.pause)
            print(f"Model calls: {fetched.calls}, stored: {fetched.stored}, errors: {len(fetched.errors)}"
                  + (f", stopped: {fetched.stopped}" if fetched.stopped else ""))

    result = evaluate_faithfulness(cases, cache, model)
    status = export_human_sample(result["graded"])
    report = markdown(result, read_human_grades(), status)
    REPORT_PATH.write_text(report, encoding="utf-8")
    print(report[report.index("### All"):report.index("### Transactions")].strip())
    print(f"\nHuman sheet: {status}. Wrote {REPORT_PATH.relative_to(BACKEND_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
