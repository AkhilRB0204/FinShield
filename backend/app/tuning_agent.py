"""Tuning agent: proposes transaction rule-weight changes and verifies them.

It never edits ``rules.py``. It writes a proposal for a person to approve and
apply by hand.

Seeds are split: the search sees only the tuning seeds (42, 7, 1234). A
proposal is accepted only if, on the held-out seeds (2026, 99) and on PaySim
when ``backend/data/external/paysim.csv`` exists, recall does not drop, false
positives do not rise, and at least one of them improves. It must also leave
every test passing. Held-out data decides, but never steers the search: a
candidate reaches it only after it has improved the tuning seeds.

Run from ``backend/``::

    python -m app.tuning_agent [--llm] [--rounds N] [--reviews FILE]

- Offline (default): a bounded search. Every weight moves by -10, -5, +5 or +10,
  one or two weights at a time, for up to ``--rounds`` rounds, each starting
  from the best candidate so far.
- ``--llm``: the configured model (Gemini) reads the registry, the tuning-seed
  metrics and a summary of the tuning-seed misses, and proposes up to five
  changes with reasons as JSON. At most three calls per run. It never sees
  held-out numbers, a transaction, or the ground-truth label field.

Analyst reviews (``--reviews FILE``, the JSON that ``GET /reviews`` returns, or
``run(reviews=...)``) add labelled data to the tuning side only. Reviews are of
the served dataset, which is generated from seed 42, a tuning seed, so they
never touch held-out data. A confirmed flag counts as one more episode to
catch; a transaction marked as a false positive counts as one more legitimate
transaction not to flag. Held-out seeds still decide. Analyst notes are never
read, and never reach the model.

Only weights change; thresholds stay where they are. ``run`` writes nothing;
the command line writes ``backend/evaluation/tuning_proposal.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from itertools import combinations, product
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from .detection import RULE_FUNCTIONS, assess_all
from .evaluate import Dataset, Metrics, _measure, evaluate, generated_datasets
from .generator import generate_dataset
from .models import Review, ReviewDecision
from .rules import MAX_SCORE, REVIEW_THRESHOLD, RULES, UNCORROBORATED_MAX_SCORE, RuleConfig, with_weights
from .scoring import compound_multiplier

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPORT_PATH = BACKEND_DIR / "evaluation" / "tuning_proposal.md"
PAYSIM_PATH = BACKEND_DIR / "data" / "external" / "paysim.csv"

TUNING_SEEDS: tuple[int, ...] = (42, 7, 1234)
HELD_OUT_SEEDS: tuple[int, ...] = (2026, 99)

STEPS: tuple[float, ...] = (-10.0, -5.0, 5.0, 10.0)
DEFAULT_ROUNDS = 2
MAX_MODEL_CALLS = 3
MAX_MODEL_CHANGES = 5
WEIGHT_RANGE = (0.0, 100.0)

Weights = dict[str, float]
Registry = Mapping[str, RuleConfig]


def current_weights(rules: Registry = RULES) -> Weights:
    return {name: cfg.weight for name, cfg in rules.items()}


def _label(name: str, rules: Registry = RULES) -> str:
    return rules[name].label


# --- Fast, exact re-scoring ---------------------------------------------------------
# No rule's firing depends on its weight: weights only turn severities into points.
# So each transaction's flags are computed once, and any weight set is re-scored by
# repeating scoring.py's arithmetic in the same order. A test checks the result is
# identical to the evaluation harness.


class Scorer(Protocol):
    def metrics(self, weights: Weights) -> Metrics: ...
    def misses(self, weights: Weights) -> list[dict[str, Any]]: ...


class FlagCache:
    def __init__(self, datasets: Sequence[Dataset], rules: Registry = RULES, threshold: float = REVIEW_THRESHOLD):
        self.rules = rules
        self.threshold = threshold
        self.runs: list[tuple[list, list[tuple[tuple[str, float], ...]]]] = []
        for profiles, transactions in datasets:
            assessments = assess_all(transactions, profiles, rules)
            order = {name: i for i, name in enumerate(RULE_FUNCTIONS)}
            flags = [tuple(sorted(((f.rule, f.severity) for f in a.flags), key=lambda rs: order[rs[0]])) for a in assessments]
            self.runs.append((transactions, flags))

    def _score(self, flags: tuple[tuple[str, float], ...], weights: Weights) -> float:
        if not flags:
            return 0.0
        raw = sum(sorted((severity * weights[rule] for rule, severity in flags), reverse=True))
        cap = MAX_SCORE if any(self.rules[rule].corroborates for rule, _ in flags) else UNCORROBORATED_MAX_SCORE
        return min(cap, raw * compound_multiplier(len(flags)))

    def scores(self, weights: Weights) -> list[tuple[list, list[float]]]:
        return [(txns, [self._score(f, weights) for f in flags]) for txns, flags in self.runs]

    def metrics(self, weights: Weights) -> Metrics:
        return _measure(self.scores(weights), self.threshold)

    def misses(self, weights: Weights) -> list[dict[str, Any]]:
        """Summaries of missed episodes and false positives: a score and indicator
        labels only, no transaction details."""
        out: list[dict[str, Any]] = []
        for (txns, scores), (_, flags) in zip(self.scores(weights), self.runs):
            best: dict[str, tuple[float, tuple]] = {}
            for txn, score, f in zip(txns, scores, flags):
                if txn.is_fraud and (txn.user_id not in best or score > best[txn.user_id][0]):
                    best[txn.user_id] = (score, f)
                elif not txn.is_fraud and score >= self.threshold:
                    out.append({"kind": "false positive", "score": round(score, 2), "indicators": [_label(r, self.rules) for r, _ in f]})
            for score, f in best.values():
                if score < self.threshold:
                    out.append({"kind": "missed episode", "score": round(score, 2), "indicators": [_label(r, self.rules) for r, _ in f]})
        return out


# --- Analyst reviews as labelled data --------------------------------------------------------


@dataclass(frozen=True)
class ReviewMetrics:
    confirmed: int  # reviewed flags the analyst confirmed
    confirmed_flagged: int  # of those, still flagged with these weights
    false_positives: int  # reviewed flags the analyst marked as false positives
    false_positives_flagged: int  # of those, still flagged with these weights


def parse_reviews(items: Sequence[Any]) -> tuple[dict[str, ReviewDecision], int]:
    """Transaction id -> decision from ``Review`` objects or the dicts that
    ``GET /reviews`` returns. Notes are ignored. Returns the labels and how many
    items were unusable.

    A transaction can carry a label from an analyst and one from the customer
    (a simulated confirmation). When both exist the analyst's is used: the
    analyst saw the customer's answer too. An item without a source is an
    analyst's, as every review was before sources were recorded."""
    by_source: dict[str, dict[str, ReviewDecision]] = {"analyst": {}, "customer": {}}
    unusable = 0
    for item in items:
        if isinstance(item, Review):
            by_source[item.source][item.transaction_id] = item.decision
            continue
        try:
            tid, decision = item["transaction_id"], ReviewDecision(item["decision"])
            source = item.get("source", "analyst")
        except (TypeError, KeyError, ValueError, AttributeError):
            unusable += 1
            continue
        if not isinstance(tid, str) or source not in by_source:
            unusable += 1
            continue
        by_source[source][tid] = decision
    return {**by_source["customer"], **by_source["analyst"]}, unusable


class ReviewLabels:
    """Reviewed transactions of the served dataset, re-scored exactly like
    ``FlagCache``. ``dataset`` defaults to the one the API serves (seed 42)."""

    def __init__(
        self,
        labels: Mapping[str, ReviewDecision],
        dataset: Optional[Dataset] = None,
        rules: Registry = RULES,
        threshold: float = REVIEW_THRESHOLD,
    ):
        cache = FlagCache([dataset if dataset is not None else generate_dataset()], rules, threshold)
        txns, flags = cache.runs[0]
        by_id = {t.transaction_id: f for t, f in zip(txns, flags)}
        self.cache = cache
        self.threshold = threshold
        self.items = [(by_id[tid], decision) for tid, decision in sorted(labels.items()) if tid in by_id]
        self.unknown = sum(tid not in by_id for tid in labels)

    def __len__(self) -> int:
        return len(self.items)

    def metrics(self, weights: Weights) -> ReviewMetrics:
        counts = {ReviewDecision.CONFIRMED: [0, 0], ReviewDecision.FALSE_POSITIVE: [0, 0]}
        for flags, decision in self.items:
            counts[decision][0] += 1
            counts[decision][1] += self.cache._score(flags, weights) >= self.threshold
        (c, cf), (f, ff) = counts[ReviewDecision.CONFIRMED], counts[ReviewDecision.FALSE_POSITIVE]
        return ReviewMetrics(c, cf, f, ff)

    def misses(self, weights: Weights) -> list[dict[str, Any]]:
        out = []
        for flags, decision in self.items:
            score = self.cache._score(flags, weights)
            flagged = score >= self.threshold
            if decision is ReviewDecision.FALSE_POSITIVE and flagged:
                kind = "analyst-marked false positive"
            elif decision is ReviewDecision.CONFIRMED and not flagged:
                kind = "analyst-confirmed flag no longer flagged"
            else:
                continue
            out.append({"kind": kind, "score": round(score, 2), "indicators": [_label(r, self.cache.rules) for r, _ in flags]})
        return out


class WithReviews:
    """A tuning scorer plus analyst reviews: confirmed flags join the episodes,
    false positives join the legitimate transactions."""

    def __init__(self, base: Scorer, labels: ReviewLabels):
        self.base = base
        self.labels = labels

    def metrics(self, weights: Weights) -> Metrics:
        m, r = self.base.metrics(weights), self.labels.metrics(weights)
        return Metrics(
            threshold=m.threshold,
            episodes=m.episodes + r.confirmed,
            episodes_caught=m.episodes_caught + r.confirmed_flagged,
            legitimate=m.legitimate + r.false_positives,
            false_positives=m.false_positives + r.false_positives_flagged,
            fraud_transactions=m.fraud_transactions + r.confirmed,
            fraud_transactions_flagged=m.fraud_transactions_flagged + r.confirmed_flagged,
        )

    def misses(self, weights: Weights) -> list[dict[str, Any]]:
        return self.base.misses(weights) + self.labels.misses(weights)


# --- Judging --------------------------------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reasons: tuple[str, ...]


def improves(before: Any, after: Any) -> bool:
    """Recall not lower, false positives not higher, and at least one better."""
    recall_b, recall_a = _recall(before), _recall(after)
    return recall_a >= recall_b and after.false_positives <= before.false_positives and (
        recall_a > recall_b or after.false_positives < before.false_positives
    )


def _recall(m: Any) -> float:
    return m.episode_recall if hasattr(m, "episode_recall") else m.recall


def judge(before: Any, after: Any, data: str) -> Verdict:
    """The held-out test for one dataset."""
    reasons = []
    if _recall(after) < _recall(before):
        reasons.append(f"recall drops on {data} ({_recall(before):.1%} to {_recall(after):.1%})")
    if after.false_positives > before.false_positives:
        reasons.append(f"false positives rise on {data} ({before.false_positives} to {after.false_positives})")
    return Verdict(not reasons, tuple(reasons))


# --- Candidates -------------------------------------------------------------------------


@dataclass
class Candidate:
    changes: dict[str, float]  # rule -> proposed weight
    reasons: dict[str, str] = field(default_factory=dict)
    source: str = "search"
    tuning: Optional[Metrics] = None

    def weights(self, base: Weights) -> Weights:
        return {**base, **self.changes}


def _in_range(weight: float) -> bool:
    return WEIGHT_RANGE[0] <= weight <= WEIGHT_RANGE[1]


def neighbours(base: Weights) -> list[dict[str, float]]:
    """Every change of one or two weights by a step in ``STEPS``, kept in range."""
    singles = [{n: base[n] + s} for n in base for s in STEPS if _in_range(base[n] + s)]
    pairs = [
        {a: base[a] + sa, b: base[b] + sb}
        for a, b in combinations(base, 2)
        for sa, sb in product(STEPS, STEPS)
        if _in_range(base[a] + sa) and _in_range(base[b] + sb)
    ]
    return singles + pairs


def _rank(candidate_metrics: Metrics, change: Mapping[str, float], base: Weights) -> tuple:
    return (
        -candidate_metrics.episodes_caught,
        candidate_metrics.false_positives,
        len(change),
        sum(abs(v - base[k]) for k, v in change.items()),
        tuple(sorted(change.items())),
    )


def _effect(before: Metrics, after: Metrics) -> str:
    parts = []
    if after.episodes_caught > before.episodes_caught:
        parts.append(f"caught {after.episodes_caught - before.episodes_caught} more episodes")
    if after.false_positives < before.false_positives:
        parts.append(f"removed {before.false_positives - after.false_positives} false positives")
    return " and ".join(parts) or "changed nothing"


def search_offline(tuning: Scorer, base: Weights, rounds: int) -> tuple[Optional[Candidate], dict[str, Any]]:
    """Bounded greedy search on the tuning seeds only."""
    start = tuning.metrics(base)
    current, current_m = dict(base), start
    tried = 0
    rounds_used = 0
    for _ in range(max(0, rounds)):
        best: Optional[tuple[tuple, dict[str, float], Metrics]] = None
        for change in neighbours(current):
            tried += 1
            m = tuning.metrics({**current, **change})
            if improves(current_m, m):
                key = _rank(m, change, current)
                if best is None or key < best[0]:
                    best = (key, change, m)
        if best is None:
            break
        rounds_used += 1
        current, current_m = {**current, **best[1]}, best[2]

    log = {"mode": "offline search", "candidates_tried": tried, "rounds": rounds_used, "start": start}
    changes = {k: v for k, v in current.items() if v != base[k]}
    if not changes:
        return None, log
    effect = _effect(start, current_m)
    reasons = {
        name: (
            f"{'Raising' if weight > base[name] else 'Lowering'} {_label(name)} from {base[name]:g} to {weight:g}"
            + (" was part of a combined change that" if len(changes) > 1 else "")
            + f" {effect} on the tuning seeds."
        )
        for name, weight in changes.items()
    }
    return Candidate(changes, reasons, "search", current_m), log


# --- Model proposals (--llm) -------------------------------------------------------------


class MalformedProposal(ValueError):
    pass


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _model_prompt(
    base: Weights, metrics: Metrics, misses: list[dict[str, Any]], history: list[dict[str, Any]], reviewed: int = 0
) -> str:
    registry = [
        {"indicator": cfg.label, "weight": base[name], "detects": cfg.description, "independent_signal": cfg.corroborates}
        for name, cfg in RULES.items()
    ]
    shown_misses = misses[:20]
    return (
        "You are proposing weight changes for a deterministic, rule-based transaction risk scorer. "
        "Each indicator that fires adds weight x severity (0 to 1) points; when 3 or more fire the sum is "
        "multiplied by a small bonus; scores are capped at 100, and at 45 when only non-independent indicators "
        f"fire. Transactions scoring {REVIEW_THRESHOLD:g} or more are flagged for review; the threshold does not change.\n\n"
        f"Indicators:\n{json.dumps(registry, indent=2)}\n\n"
        "Current results on the tuning data: "
        f"{metrics.episodes_caught} of {metrics.episodes} theft episodes caught, "
        f"{metrics.false_positives} of {metrics.legitimate} legitimate transactions flagged.\n"
        + (
            f"These totals include {reviewed} analyst reviews of flagged transactions: each confirmed flag counts "
            "as an episode, and each transaction an analyst marked as a false positive counts as a legitimate "
            "transaction.\n"
            if reviewed else ""
        )
        + f"Misses ({len(misses)} in total, first {len(shown_misses)} shown):\n{json.dumps(shown_misses, indent=2)}\n\n"
        + (f"Earlier proposals this run and their effect on the tuning data:\n{json.dumps(history, indent=2)}\n\n" if history else "")
        + f"Propose at most {MAX_MODEL_CHANGES} weight changes that would catch more episodes or flag fewer "
        "legitimate transactions without making the other worse. Weights must stay between "
        f"{WEIGHT_RANGE[0]:g} and {WEIGHT_RANGE[1]:g}. If nothing is worth changing, return an empty list.\n"
        'Respond with JSON only: {"changes": [{"indicator": "<indicator name as listed>", '
        '"new_weight": <number>, "reason": "<one sentence>"}]}'
    )


def parse_model_proposal(content: Optional[str], base: Weights) -> tuple[Candidate, list[str]]:
    """Validate a model response into a candidate and a list of skipped items.
    Raises ``MalformedProposal`` when the response is not the expected JSON."""
    try:
        data = json.loads(_FENCE_RE.sub("", content or ""))
    except json.JSONDecodeError as exc:
        raise MalformedProposal(f"the response is not valid JSON ({exc.msg})") from None
    items = data.get("changes") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise MalformedProposal("the response has no list of changes")

    by_label = {cfg.label.lower(): name for name, cfg in RULES.items()}
    changes: dict[str, float] = {}
    reasons: dict[str, str] = {}
    skipped: list[str] = []
    for n, item in enumerate(items, 1):
        if len(changes) >= MAX_MODEL_CHANGES:
            skipped.append(f"item {n} is beyond the limit of {MAX_MODEL_CHANGES} changes")
            continue
        if not isinstance(item, dict):
            skipped.append(f"item {n} is not an object")
            continue
        name = by_label.get(str(item.get("indicator", "")).strip().lower())
        weight = item.get("new_weight")
        reason = item.get("reason")
        if name is None:
            skipped.append(f"item {n} names an unknown indicator")
        elif isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or not _in_range(float(weight)):
            skipped.append(f"item {n} has a weight that is not a number between {WEIGHT_RANGE[0]:g} and {WEIGHT_RANGE[1]:g}")
        elif float(weight) == base[name]:
            skipped.append(f"item {n} does not change {_label(name)}")
        elif name in changes:
            skipped.append(f"item {n} repeats {_label(name)}")
        elif not isinstance(reason, str) or not reason.strip():
            skipped.append(f"item {n} gives no reason")
        else:
            changes[name] = float(weight)
            reasons[name] = " ".join(reason.split())[:400]
    return Candidate(changes, reasons, "model"), skipped


def _is_rate_limited(exc: BaseException) -> bool:
    return getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError"


def propose_with_model(client: Any, model: str, tuning: Scorer, base: Weights, rounds: int) -> tuple[list[Candidate], dict[str, Any]]:
    start = tuning.metrics(base)
    log: dict[str, Any] = {"mode": "model proposals", "calls": 0, "answered": 0, "events": [], "skipped": [], "start": start}
    candidates: list[Candidate] = []
    history: list[dict[str, Any]] = []
    reviewed = len(tuning.labels) if isinstance(tuning, WithReviews) else 0
    for number in range(1, min(rounds, MAX_MODEL_CALLS) + 1):
        try:
            log["calls"] += 1
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": _model_prompt(base, start, tuning.misses(base), history, reviewed)}],
                response_format={"type": "json_object"},
            )
            candidate, skipped = parse_model_proposal(response.choices[0].message.content, base)
        except MalformedProposal as exc:
            log["events"].append(f"Call {number}: {exc}; skipped.")
            continue
        except Exception as exc:  # noqa: BLE001 - any API failure ends the model rounds
            reason = "was rate limited (429)" if _is_rate_limited(exc) else f"failed ({type(exc).__name__})"
            log["events"].append(f"Call {number} {reason}; no further calls.")
            break
        log["answered"] += 1
        log["skipped"].extend(f"Call {number}: {s}" for s in skipped)
        if not candidate.changes:
            log["events"].append(f"Call {number}: the model proposed no changes.")
            history.append({"proposed": {}, "result": "no changes proposed"})
            continue
        candidate.tuning = tuning.metrics(candidate.weights(base))
        better = improves(start, candidate.tuning)
        history.append({
            "proposed": {_label(k): v for k, v in candidate.changes.items()},
            "episodes_caught": candidate.tuning.episodes_caught,
            "false_positives": candidate.tuning.false_positives,
            "improved_tuning_data": better,
        })
        log["events"].append(
            f"Call {number}: {len(candidate.changes)} changes; tuning data {_effect(start, candidate.tuning)}"
            + ("" if better else ", so it does not go forward") + "."
        )
        if better:
            candidates.append(candidate)
    return candidates, log


# --- Verification --------------------------------------------------------------------------


def run_test_suite(weights: Weights) -> tuple[bool, str]:
    """The full test suite in a separate process, with ``weights`` applied in memory
    through ``tests/conftest.py``. Nothing is written."""
    env = {**os.environ, "FINSHIELD_TEST_WEIGHTS": json.dumps(weights)}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=1200,
    )
    lines = [line for line in proc.stdout.strip().splitlines() if line.strip()]
    return proc.returncode == 0, (lines[-1] if lines else proc.stderr.strip()[-300:])


def _paysim(weights: Weights, path: Path, sample: Optional[int]) -> Any:
    from .external_eval import evaluate as paysim_evaluate

    return paysim_evaluate(path, sample=sample, rules=with_weights(weights))["current"]


def run(
    *,
    use_model: bool = False,
    client: Any = None,
    model: str = "",
    rounds: int = DEFAULT_ROUNDS,
    tuning: Optional[Scorer] = None,
    held_out: Optional[Scorer] = None,
    paysim_path: Optional[Path] = PAYSIM_PATH,
    paysim_sample: Optional[int] = None,
    test_runner: Callable[[Weights], tuple[bool, str]] = run_test_suite,
    authoritative: bool = True,
    reviews: Optional[Sequence[Any]] = None,
    review_dataset: Optional[Dataset] = None,
) -> dict[str, Any]:
    """Search, verify and return the proposal. Writes nothing; never edits rules.

    ``tuning`` and ``held_out`` default to the seed split. With ``authoritative``,
    the before and after numbers reported come from the evaluation harness itself.
    ``reviews`` (``Review`` objects or ``GET /reviews`` dicts) of ``review_dataset``
    (default: the served dataset, seed 42) join the tuning side only.
    """
    base = current_weights()
    fingerprint = json.dumps({n: [c.weight, c.params] for n, c in RULES.items()}, sort_keys=True, default=str)
    tuning_data = generated_datasets(TUNING_SEEDS) if tuning is None else None
    held_data = generated_datasets(HELD_OUT_SEEDS) if held_out is None else None
    tuning = tuning or FlagCache(tuning_data)
    held_out = held_out or FlagCache(held_data)

    review_labels: Optional[ReviewLabels] = None
    unusable_reviews = 0
    if reviews:
        labels, unusable_reviews = parse_reviews(reviews)
        review_labels = ReviewLabels(labels, review_dataset)
        unusable_reviews += review_labels.unknown
        if len(review_labels):
            tuning = WithReviews(tuning, review_labels)

    # 1. Search on the tuning seeds only.
    log: dict[str, Any] = {}
    candidates: list[Candidate] = []
    if use_model and client is not None:
        candidates, log = propose_with_model(client, model, tuning, base, rounds)
    if not candidates and (not use_model or client is None or not log.get("answered")):
        found, search_log = search_offline(tuning, base, rounds)
        if use_model:
            fallback = "No model is configured" if client is None else "No model call returned a usable proposal"
            search_log["events"] = log.get("events", []) + [f"{fallback}; used the offline search instead."]
            search_log["mode"] = "offline search (model fallback)"
        log = {**search_log, **{k: v for k, v in log.items() if k in ("calls", "skipped")}}
        candidates = [found] if found else []

    start_tuning = tuning.metrics(base)
    best = min(candidates, key=lambda c: _rank(c.tuning, c.changes, base)) if candidates else None

    # 2. Held-out verification of the best tuning candidate.
    held_before = held_out.metrics(base)
    verdicts: list[str] = []
    accepted = False
    after_held = after_tuning = None
    paysim_before = paysim_after = None
    tests: Optional[tuple[bool, str]] = None
    use_paysim = paysim_path is not None and Path(paysim_path).exists()
    if use_paysim:
        paysim_before = _paysim(base, Path(paysim_path), paysim_sample)

    if best is not None:
        proposed = best.weights(base)
        after_tuning = best.tuning
        after_held = held_out.metrics(proposed)
        verdict = judge(held_before, after_held, "the held-out seeds")
        verdicts += verdict.reasons
        passed = verdict.accepted
        if use_paysim:
            paysim_after = _paysim(proposed, Path(paysim_path), paysim_sample)
            pv = judge(paysim_before, paysim_after, "PaySim")
            verdicts += pv.reasons
            passed = passed and pv.accepted
        held_improved = improves(held_before, after_held) or (use_paysim and improves(paysim_before, paysim_after))
        if passed and not held_improved:
            verdicts.append("neither recall nor false positives improve on held-out data")
            passed = False
        if passed:
            tests = test_runner(proposed)
            if not tests[0]:
                verdicts.append(f"the test suite fails with these weights ({tests[1]})")
                passed = False
        accepted = passed

    # 3. Authoritative numbers from the harness itself. These are the seeds alone;
    # reviews are reported on their own row.
    if authoritative and tuning_data is not None and held_data is not None:
        start_tuning = evaluate(datasets=tuning_data)
        held_before = evaluate(datasets=held_data)
        if best is not None:
            after_tuning = evaluate(weights=best.changes, datasets=tuning_data)
            after_held = evaluate(weights=best.changes, datasets=held_data)
    reviews_before = reviews_after = None
    if review_labels is not None and len(review_labels):
        reviews_before = review_labels.metrics(base)
        if best is not None:
            reviews_after = review_labels.metrics(best.weights(base))

    if json.dumps({n: [c.weight, c.params] for n, c in RULES.items()}, sort_keys=True, default=str) != fingerprint:
        raise RuntimeError("The rule registry changed during tuning. The tuning agent must never modify rules.")

    return {
        "mode": log.get("mode", "offline search"),
        "log": {k: v for k, v in log.items() if k != "start"},
        "tuning_seeds": list(TUNING_SEEDS),
        "held_out_seeds": list(HELD_OUT_SEEDS),
        "paysim": {"used": use_paysim, "sample": paysim_sample},
        "threshold": REVIEW_THRESHOLD,
        "current_weights": base,
        "candidate": None if best is None else {"changes": best.changes, "reasons": best.reasons, "source": best.source},
        "accepted": accepted,
        "rejected_because": verdicts,
        "tests": None if tests is None else {"passed": tests[0], "summary": tests[1]},
        "tuning_before": start_tuning,
        "tuning_after": after_tuning,
        "held_out_before": held_before,
        "held_out_after": after_held,
        "paysim_before": paysim_before,
        "paysim_after": paysim_after,
        "reviews": None if reviews is None else {
            "used": len(review_labels) if review_labels is not None else 0,
            "unusable": unusable_reviews,
            "before": reviews_before,
            "after": reviews_after,
        },
    }


# --- Report ------------------------------------------------------------------------------


def _row(label: str, m: Any) -> str:
    if m is None:
        return "n/a"
    if hasattr(m, "episode_recall"):
        return f"{m.episodes_caught} of {m.episodes} episodes ({m.episode_recall:.1%}), {m.false_positives} of {m.legitimate} false positives"
    return f"{m.true_positives} of {m.fraud} labelled fraud ({m.recall:.2%}), {m.false_positives} of {m.legitimate} false positives"


def _review_row(r: ReviewMetrics) -> str:
    return (
        f"{r.confirmed_flagged} of {r.confirmed} confirmed flags still flagged, "
        f"{r.false_positives_flagged} of {r.false_positives} marked false positives still flagged"
    )


def markdown(result: dict[str, Any]) -> str:
    cand = result["candidate"]
    base = result["current_weights"]
    accepted = result["accepted"]
    out = ["# Tuning proposal"]
    if accepted:
        out.append(
            f"**Proposed: {len(cand['changes'])} weight change{'s' if len(cand['changes']) != 1 else ''}, awaiting human approval.** "
            "Nothing has been applied. To adopt it, a person edits the weights in `backend/app/rules.py`."
        )
    else:
        out.append("**Nothing worth changing.** The current weights stay as they are; this is a valid outcome.")
        if cand is None:
            out.append(
                "No candidate improved the tuning data, so none went on to held-out data. "
                f"On the tuning seeds the current weights already score {_row('', result['tuning_before'])}."
            )
        else:
            out.append("The best tuning candidate was rejected: " + "; ".join(result["rejected_because"]) + ".")

    out.append("## Results")
    lines = ["| Data | Current weights | Proposed weights |", "|---|---|---|"]
    lines.append(
        f"| **Held-out seeds {', '.join(map(str, result['held_out_seeds']))}** (decides) | "
        f"{_row('', result['held_out_before'])} | {_row('', result['held_out_after']) if cand else 'no candidate'} |"
    )
    if result["paysim"]["used"]:
        note = f" (first {result['paysim']['sample']:,} rows)" if result["paysim"]["sample"] else ""
        lines.append(
            f"| **PaySim{note}** (held out, decides) | {_row('', result['paysim_before'])} | "
            f"{_row('', result['paysim_after']) if result['paysim_after'] is not None else 'not reached'} |"
        )
    lines.append(
        f"| Tuning seeds {', '.join(map(str, result['tuning_seeds']))} (searched) | "
        f"{_row('', result['tuning_before'])} | {_row('', result['tuning_after']) if cand else 'no candidate'} |"
    )
    reviews = result.get("reviews")
    if reviews and reviews["before"] is not None:
        lines.append(
            f"| Analyst reviews, served dataset (searched) | {_review_row(reviews['before'])} | "
            f"{_review_row(reviews['after']) if reviews['after'] is not None else 'no candidate'} |"
        )
    out.append("\n".join(lines))
    if not result["paysim"]["used"]:
        out.append("PaySim was not used: `backend/data/external/paysim.csv` does not exist.")
    if reviews is not None:
        out.append(
            f"Analyst reviews used as extra tuning labels: {reviews['used']}"
            + (f" ({reviews['unusable']} skipped: unreadable or not in the served dataset)" if reviews["unusable"] else "")
            + ". They come from the served dataset (seed 42, a tuning seed) and never from held-out data."
        )

    if cand:
        out.append("## Weights")
        table = ["| Rule | Current | Proposed | Reason |", "|---|---:|---:|---|"]
        for name in base:
            if name in cand["changes"]:
                table.append(f"| {_label(name)} | {base[name]:g} | {cand['changes'][name]:g} | {cand['reasons'].get(name, '')} |")
        table += [f"| {_label(n)} | {base[n]:g} | unchanged | |" for n in base if n not in cand["changes"]]
        out.append("\n".join(table))

    log = result["log"]
    how = [
        f"- Search: {result['mode']}. "
        + (
            (f"{log['candidates_tried']:,} candidates tried; {log['rounds']} round{'s' if log['rounds'] != 1 else ''} improved the tuning data."
             if log["rounds"] else f"{log['candidates_tried']:,} candidates tried; none improved the tuning data.")
            if "candidates_tried" in log else ""
        )
        + (f" Model calls: {log['calls']}." if "calls" in log else ""),
        f"- Tuning seeds {', '.join(map(str, result['tuning_seeds']))} steer the search. Held-out seeds "
        f"{', '.join(map(str, result['held_out_seeds']))}"
        + (" and PaySim" if result["paysim"]["used"] else "")
        + " decide: recall must not drop, false positives must not rise, and at least one must improve.",
        f"- Only weights change. The review threshold stays at {result['threshold']:g}.",
        "- A proposal must also keep every test passing; it is checked in a separate test process with the weights "
        "applied in memory. "
        + (f"Result: {result['tests']['summary']}." if result["tests"] else "Not run: no candidate reached it."),
    ]
    how += [f"- {event}" for event in log.get("events", [])]
    if log.get("skipped"):
        how.append(f"- Skipped model items: {'; '.join(log['skipped'][:5])}.")
    out += ["## How this was decided", "\n".join(how)]
    return "\n\n".join(out) + "\n"


PROPOSAL_FORMAT = "finshield-tuning-proposal/1"


def proposal_record(result: Mapping[str, Any]) -> dict[str, Any]:
    """The proposal as data, for shadow mode (``SHADOW_REGISTRY``) to load: the
    weights it was made against and the weights it proposes. Applying it is
    still a person's decision; shadow mode only scores alongside the live rules."""
    cand = result["candidate"]
    return {
        "format": PROPOSAL_FORMAT,
        "accepted": bool(result["accepted"]),
        "threshold": result["threshold"],
        "current_weights": dict(result["current_weights"]),
        "changes": {} if cand is None else dict(cand["changes"]),
        "reasons": {} if cand is None else dict(cand["reasons"]),
        "source": None if cand is None else cand["source"],
    }


def write_proposal(text: str, path: Path = REPORT_PATH) -> Path:
    """Write the report. Refuses any path inside the application code."""
    target = Path(path).resolve()
    if target.suffix == ".py" or (BACKEND_DIR / "app").resolve() in target.parents:
        raise ValueError(f"Refusing to write {target}: the tuning agent never writes application code or rules.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.tuning_agent", description="Propose rule-weight changes; never applies them.")
    parser.add_argument("--llm", action="store_true", help=f"ask the configured model for proposals (at most {MAX_MODEL_CALLS} calls)")
    parser.add_argument("--rounds", type=int, default=DEFAULT_ROUNDS, help="search rounds, or model calls with --llm")
    parser.add_argument("--paysim-sample", type=int, default=None, help="score only the first N PaySim rows")
    parser.add_argument("--output", type=Path, default=REPORT_PATH)
    parser.add_argument(
        "--reviews", type=Path, default=None,
        help="JSON list of analyst reviews, as GET /reviews returns it, used as extra tuning labels",
    )
    args = parser.parse_args(argv)

    reviews = None
    if args.reviews is not None:
        try:
            reviews = json.loads(args.reviews.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            parser.error(f"could not read reviews from {args.reviews}: {exc}")
        if not isinstance(reviews, list):
            parser.error(f"{args.reviews} must hold a JSON list of reviews")

    client, model = None, ""
    if args.llm:
        from dotenv import load_dotenv

        from . import llm

        load_dotenv()
        client, model = llm.openai_client(), llm.model_name()
    result = run(
        use_model=args.llm, client=client, model=model, rounds=args.rounds,
        paysim_sample=args.paysim_sample, reviews=reviews,
    )
    path = write_proposal(markdown(result), args.output)
    data_path = write_proposal(json.dumps(proposal_record(result), indent=2, sort_keys=True) + "\n", args.output.with_suffix(".json"))
    verdict = "proposal awaiting approval" if result["accepted"] else "nothing worth changing"
    print(f"Tuning agent ({result['mode']}): {verdict}.")
    print(f"Held-out before: {_row('', result['held_out_before'])}")
    if result["held_out_after"] is not None:
        print(f"Held-out after:  {_row('', result['held_out_after'])}")
    print(f"Wrote {path}")
    print(f"Wrote {data_path} (load it in shadow mode with SHADOW_REGISTRY)")


if __name__ == "__main__":
    main()
