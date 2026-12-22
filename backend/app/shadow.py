"""Shadow mode: score with a proposed registry alongside the live one.

Opt-in with ``SHADOW_REGISTRY=path``; off by default. The path names the tuning
agent's ``evaluation/tuning_proposal.json`` or any JSON file of weights (see
``load_shadow_registry``).

The proposal never affects a decision. Shadow scores are computed from the same
transactions, profiles and history as the live ones, kept in this module's own
store, and never written to the live store: the live assessment, the audit
trail and every API response are the same with shadow mode on or off. Nothing
here is in the scoring path; a failure here is logged and the live answer
stands.

Each shadow result is stored with the live decision it shadows and, for a
stored transaction, the sequence of the audit record of that decision. Results
are held in memory: they are a deterministic function of the store and the
proposal, so a restart computes the same ones again.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Literal, Mapping, Optional, Sequence

from pydantic import BaseModel

from .ask import customer_label, transaction_label
from .detection import assess, assess_all
from .evaluate import DEFAULT_SEEDS, Metrics, _measure, evaluate, generated_datasets
from .explainer import indicator_label
from .models import RiskAssessment, RiskLevel, Transaction, UserProfile
from .registry_version import RegistryVersion, current_version
from .replay import version_text
from .rules import REVIEW_THRESHOLD, RULES, SHADOW_RULES, RuleConfig, with_weights

logger = logging.getLogger(__name__)

Registry = Mapping[str, RuleConfig]

SHADOW_ENV = "SHADOW_REGISTRY"
BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PROPOSAL_PATH = BACKEND_DIR / "evaluation" / "tuning_proposal.json"
# The same bounds the tuning agent proposes within.
WEIGHT_RANGE = (0.0, 100.0)
# Shadowed checks (POST /analyze) kept in memory; the oldest go first.
MAX_CHECKS = 1000
DEFAULT_EXAMPLES = 5
MAX_EXAMPLES = 25


class ShadowRegistryError(ValueError):
    """A proposal that cannot be shadowed, with the reason in readable words."""


# --- The proposed registry ---------------------------------------------------------------------


@dataclass(frozen=True)
class ShadowRegistry:
    source: Path
    rules: dict[str, RuleConfig]
    threshold: float
    version: RegistryVersion
    # rule -> (live weight, proposed weight), only for weights that differ.
    changes: dict[str, tuple[float, float]]
    # The tuning agent's verdict, when the file is one of its proposals.
    accepted: Optional[bool]
    # Rules whose live weight is no longer the one the proposal was made against.
    stale: tuple[str, ...]


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ShadowRegistryError(f"{what} must be a finite number.")
    return float(value)


def _resolve(path: str | Path) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute() and not p.exists() and (BACKEND_DIR / p).exists():
        p = BACKEND_DIR / p
    return p


def load_shadow_registry(
    path: str | Path, live_rules: Registry = RULES, live_threshold: float = REVIEW_THRESHOLD
) -> ShadowRegistry:
    """The registry to shadow: the live one with the file's weights applied.

    The file is one of:

    - the tuning agent's proposal (``tuning_proposal.json``): its ``changes``
      are applied, and its ``current_weights`` show whether it was made against
      the live weights;
    - ``{"weights": {rule: weight}, "threshold": 30}``, threshold optional;
    - ``{rule: weight}``.

    Only weights change, within the tuning agent's range. A proposal cannot
    change the review threshold; the plain formats may. The ``weights`` format
    may also name ``"shadow_rules"``: rules from ``SHADOW_RULES``, which are never
    live, added to the shadowed registry (and weightable like any other).
    """
    p = _resolve(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ShadowRegistryError(f"There is no proposal file at {p}. Run python -m app.tuning_agent to write one.") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ShadowRegistryError(f"Could not read the proposal file {p}: {exc}") from None
    if not isinstance(data, dict):
        raise ShadowRegistryError(f"{p} must hold a JSON object.")

    accepted: Optional[bool] = None
    added: tuple[str, ...] = ()
    base: Mapping[str, Any] = {}
    threshold = live_threshold
    if "changes" in data:
        weights, base, accepted = data["changes"], data.get("current_weights") or {}, data.get("accepted")
        if not isinstance(base, dict):
            raise ShadowRegistryError("The proposal's current weights must be a JSON object.")
        if accepted is not None and not isinstance(accepted, bool):
            raise ShadowRegistryError("The proposal's verdict must be true or false.")
    elif "weights" in data:
        weights = data["weights"]
        names = data.get("shadow_rules", [])
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ShadowRegistryError("The shadow rules must be a list of rule names.")
        unknown_shadow = [n for n in names if n not in SHADOW_RULES]
        if unknown_shadow:
            raise ShadowRegistryError(f"{len(unknown_shadow)} of the named shadow rules do not exist.")
        live_rules = {**live_rules, **{n: SHADOW_RULES[n] for n in names}}
        added = tuple(names)
        if "threshold" in data:
            threshold = _number(data["threshold"], "The review threshold")
            if not 0 < threshold <= 100:
                raise ShadowRegistryError("The review threshold must be above 0 and at most 100.")
    else:
        weights = data
    if not isinstance(weights, dict):
        raise ShadowRegistryError("The proposed weights must be a JSON object.")

    unknown = [name for name in weights if name not in live_rules]
    if unknown:
        raise ShadowRegistryError(
            f"The proposal names {len(unknown)} indicator(s) the live registry does not have; "
            "it was probably made for a different version of the rules."
        )
    proposed: dict[str, float] = {}
    for name, value in weights.items():
        weight = _number(value, f"The proposed weight for {indicator_label(name, live_rules)}")
        if not WEIGHT_RANGE[0] <= weight <= WEIGHT_RANGE[1]:
            raise ShadowRegistryError(
                f"The proposed weight for {indicator_label(name, live_rules)} is outside "
                f"{WEIGHT_RANGE[0]:g} to {WEIGHT_RANGE[1]:g}."
            )
        proposed[name] = weight

    changes = {n: (live_rules[n].weight, w) for n, w in proposed.items() if w != live_rules[n].weight}
    # A rule that is not live counts as a change from 0 points.
    for n in added:
        changes[n] = (0.0, proposed.get(n, live_rules[n].weight))
    if not changes and threshold == live_threshold:
        raise ShadowRegistryError(f"{p} proposes nothing different from the live rules, so there is nothing to shadow.")
    stale = tuple(sorted(
        n for n, w in base.items()
        if n in live_rules and isinstance(w, (int, float)) and not isinstance(w, bool) and w != live_rules[n].weight
    ))
    rules = with_weights(proposed, live_rules)
    return ShadowRegistry(
        source=p,
        rules=rules,
        threshold=threshold,
        version=current_version(rules, threshold),
        changes=changes,
        accepted=accepted,
        stale=stale,
    )


# --- Stored results ----------------------------------------------------------------------------


@dataclass(frozen=True)
class ShadowRecord:
    """A live decision and the proposal's decision on the same transaction."""

    transaction_id: str
    user_id: str
    # "stored": a transaction in the store; "checked": one sent to POST /analyze.
    origin: Literal["stored", "checked"]
    # The audit record of the live decision, when there is one.
    audit_sequence: Optional[int]
    live_version: str
    live: RiskAssessment
    live_threshold: float
    shadow_version: str
    shadow: RiskAssessment
    shadow_threshold: float

    @property
    def live_flagged(self) -> bool:
        return self.live.risk_score >= self.live_threshold

    @property
    def shadow_flagged(self) -> bool:
        return self.shadow.risk_score >= self.shadow_threshold

    @property
    def decision_changed(self) -> bool:
        return self.live_flagged != self.shadow_flagged


@dataclass(frozen=True)
class _Truth:
    """What the evaluation harness's measure reads from a transaction."""

    user_id: str
    is_fraud: bool


def _points(assessment: RiskAssessment) -> dict[str, float]:
    points: dict[str, float] = {}
    for flag in assessment.flags:
        points[flag.rule] = points.get(flag.rule, 0.0) + flag.points
    return points


def responsible_rules(record: ShadowRecord) -> list[tuple[str, float, float]]:
    """The rules whose points differ between the two decisions, as
    (rule, live points, shadow points), largest difference first."""
    live, shadow = _points(record.live), _points(record.shadow)
    rows = [(rule, live.get(rule, 0.0), shadow.get(rule, 0.0)) for rule in live.keys() | shadow.keys()]
    rows = [r for r in rows if r[1] != r[2]]
    return sorted(rows, key=lambda r: (-abs(r[2] - r[1]), r[0]))


# --- Display shapes ----------------------------------------------------------------------------
#
# Reader-facing: indicator labels, never rule keys; no ground truth per transaction.


class ShadowWeightChange(BaseModel):
    indicator: str
    live_weight: float
    shadow_weight: float


class ShadowIndicatorChange(BaseModel):
    indicator: str
    live_points: float
    shadow_points: float


class ShadowExample(BaseModel):
    # For links; clients show ``transaction`` and ``customer``.
    transaction_id: str
    transaction: str
    customer: str
    live_risk_score: float
    live_risk_level: RiskLevel
    shadow_risk_score: float
    shadow_risk_level: RiskLevel
    responsible: list[ShadowIndicatorChange]
    audit_sequence: Optional[int]


class ShadowResponsibility(BaseModel):
    """How often an indicator's change in points went with a changed decision."""

    indicator: str
    flagged_by_live_only: int
    flagged_by_shadow_only: int


class ShadowMetrics(BaseModel):
    episodes: int
    episodes_caught: int
    episode_recall: float
    legitimate: int
    false_positives: int
    false_positive_rate: float

    @classmethod
    def of(cls, m: Metrics) -> "ShadowMetrics":
        return cls(
            episodes=m.episodes,
            episodes_caught=m.episodes_caught,
            episode_recall=m.episode_recall,
            legitimate=m.legitimate,
            false_positives=m.false_positives,
            false_positive_rate=m.false_positive_rate,
        )


class ShadowEvaluation(BaseModel):
    data: str
    live: ShadowMetrics
    shadow: ShadowMetrics


class ShadowSummary(BaseModel):
    live_rules: str
    shadow_rules: str
    proposal_file: str
    # The tuning agent's verdict on the proposal; ``None`` for a plain weights file.
    proposal_accepted: Optional[bool]
    notes: list[str]
    weight_changes: list[ShadowWeightChange]
    live_threshold: float
    shadow_threshold: float
    transactions_compared: int
    decisions_changed: int
    flagged_by_both: int
    flagged_by_live_only: int
    flagged_by_shadow_only: int
    risk_levels_changed: int
    scores_changed: int
    live_only_examples: list[ShadowExample]
    shadow_only_examples: list[ShadowExample]
    responsible: list[ShadowResponsibility]
    evaluation: list[ShadowEvaluation]
    checks_compared: int
    checks_changed: int


# --- Shadow mode -------------------------------------------------------------------------------


class ShadowMode:
    """Shadow scores for one proposed registry. Reads the live store; never writes it."""

    def __init__(self, registry: ShadowRegistry) -> None:
        self.registry = registry
        self._lock = threading.Lock()
        self._repo: Any = None
        self._stored: list[ShadowRecord] = []
        # Ground truth for the aggregate metrics only: never shown per transaction.
        self._is_fraud: dict[str, bool] = {}
        self._checks: deque[ShadowRecord] = deque(maxlen=MAX_CHECKS)
        self._seed_metrics: Optional[tuple[Metrics, Metrics]] = None
        self._seed_key: Any = None

    def _record(self, txn: Transaction, origin, audit_sequence, live_version, live, live_threshold, shadow) -> ShadowRecord:
        return ShadowRecord(
            transaction_id=txn.transaction_id,
            user_id=txn.user_id,
            origin=origin,
            audit_sequence=audit_sequence,
            live_version=live_version,
            live=live,
            live_threshold=live_threshold,
            shadow_version=self.registry.version.version_id,
            shadow=shadow,
            shadow_threshold=self.registry.threshold,
        )

    def score_store(self, repo) -> list[ShadowRecord]:
        """Shadow every stored transaction, once per store: the same transactions,
        in the same order and with the same history as the live scores."""
        with self._lock:
            if self._repo is not repo:
                transactions = repo.list_transactions(limit=None)
                shadows = assess_all(transactions, repo.list_profiles(), self.registry.rules)
                records, truth = [], {}
                for txn, shadow in zip(transactions, shadows):
                    live = repo.get_assessment(txn.transaction_id)
                    if live is None:
                        continue
                    trail = repo.list_audit(txn.transaction_id)
                    first = trail[0] if trail else None
                    records.append(self._record(
                        txn, "stored",
                        first.sequence if first else None,
                        first.registry_version if first else repo.registry_version.version_id,
                        live, repo.review_threshold, shadow,
                    ))
                    truth[txn.transaction_id] = txn.is_fraud
                self._repo, self._stored, self._is_fraud = repo, records, truth
            return list(self._stored)

    def observe(
        self,
        txn: Transaction,
        profile: UserProfile,
        history: Iterable[Transaction],
        live: RiskAssessment,
        live_threshold: float,
        live_version: str,
    ) -> ShadowRecord:
        """Shadow a live check (POST /analyze) after it has been scored."""
        shadow = assess(txn, profile, history, self.registry.rules)
        record = self._record(txn, "checked", None, live_version, live, live_threshold, shadow)
        with self._lock:
            self._checks.append(record)
        return record

    def checks(self) -> list[ShadowRecord]:
        with self._lock:
            return list(self._checks)

    def _seeds(self, repo, seeds: Sequence[int]) -> tuple[Metrics, Metrics]:
        key = (id(repo.rules), repo.review_threshold, tuple(seeds))
        with self._lock:
            if self._seed_key != key:
                data = generated_datasets(seeds)
                self._seed_metrics = (
                    evaluate(repo.rules, threshold=repo.review_threshold, datasets=data),
                    evaluate(self.registry.rules, threshold=self.registry.threshold, datasets=data),
                )
                self._seed_key = key
            return self._seed_metrics

    def summary(self, repo, examples: int = DEFAULT_EXAMPLES, seeds: Sequence[int] = DEFAULT_SEEDS) -> ShadowSummary:
        records = self.score_store(repo)
        reg = self.registry
        label = lambda rule: indicator_label(rule, repo.rules)  # noqa: E731

        live_only = [r for r in records if r.live_flagged and not r.shadow_flagged]
        shadow_only = [r for r in records if r.shadow_flagged and not r.live_flagged]

        def example(r: ShadowRecord) -> ShadowExample:
            return ShadowExample(
                transaction_id=r.transaction_id,
                transaction=transaction_label(r.transaction_id),
                customer=customer_label(r.user_id),
                live_risk_score=r.live.risk_score,
                live_risk_level=r.live.risk_level,
                shadow_risk_score=r.shadow.risk_score,
                shadow_risk_level=r.shadow.risk_level,
                responsible=[ShadowIndicatorChange(indicator=label(n), live_points=a, shadow_points=b) for n, a, b in responsible_rules(r)],
                audit_sequence=r.audit_sequence,
            )

        # Largest change in score first, then by id: the same examples every time.
        order = lambda r: (-abs(r.shadow.risk_score - r.live.risk_score), r.transaction_id)  # noqa: E731
        tally: dict[str, list[int]] = {}
        for group, rows in ((0, live_only), (1, shadow_only)):
            for r in rows:
                for rule, _, _ in responsible_rules(r):
                    tally.setdefault(rule, [0, 0])[group] += 1
        responsible = [
            ShadowResponsibility(indicator=label(rule), flagged_by_live_only=a, flagged_by_shadow_only=b)
            for rule, (a, b) in sorted(tally.items(), key=lambda kv: (-sum(kv[1]), kv[0]))
        ]
        if reg.threshold != repo.review_threshold and (live_only or shadow_only):
            responsible.append(ShadowResponsibility(
                indicator="Review threshold", flagged_by_live_only=len(live_only), flagged_by_shadow_only=len(shadow_only),
            ))

        served_truth = [_Truth(r.user_id, self._is_fraud[r.transaction_id]) for r in records]
        evaluation = []
        if records:
            evaluation.append(ShadowEvaluation(
                data="The served dataset",
                live=ShadowMetrics.of(_measure([(served_truth, [r.live.risk_score for r in records])], repo.review_threshold)),
                shadow=ShadowMetrics.of(_measure([(served_truth, [r.shadow.risk_score for r in records])], reg.threshold)),
            ))
        if seeds:
            live_m, shadow_m = self._seeds(repo, seeds)
            evaluation.append(ShadowEvaluation(
                data=f"{len(seeds)} seeded datasets (seeds {', '.join(str(s) for s in seeds)})",
                live=ShadowMetrics.of(live_m),
                shadow=ShadowMetrics.of(shadow_m),
            ))

        notes = []
        if reg.accepted is False:
            notes.append("The tuning agent did not accept this proposal; it is shadowed for comparison only.")
        if reg.stale:
            notes.append(
                "The live weights have changed since this proposal was made, for "
                + ", ".join(label(n) for n in reg.stale) + "."
            )
        if {r.live_version for r in records} - {current_version(repo.rules, repo.review_threshold).version_id}:
            notes.append("Some stored decisions were made with earlier rules; they are compared as they were made.")

        checks = self.checks()
        return ShadowSummary(
            live_rules=version_text(repo.registry_version.version_id, repo.registry_version.label),
            shadow_rules=f"Proposed rules ({reg.version.version_id})",
            proposal_file=reg.source.name,
            proposal_accepted=reg.accepted,
            notes=notes,
            weight_changes=[
                ShadowWeightChange(indicator=label(n), live_weight=a, shadow_weight=b)
                for n, (a, b) in sorted(reg.changes.items())
            ],
            live_threshold=repo.review_threshold,
            shadow_threshold=reg.threshold,
            transactions_compared=len(records),
            decisions_changed=len(live_only) + len(shadow_only),
            flagged_by_both=sum(r.live_flagged and r.shadow_flagged for r in records),
            flagged_by_live_only=len(live_only),
            flagged_by_shadow_only=len(shadow_only),
            risk_levels_changed=sum(r.live.risk_level != r.shadow.risk_level for r in records),
            scores_changed=sum(r.live.risk_score != r.shadow.risk_score for r in records),
            live_only_examples=[example(r) for r in sorted(live_only, key=order)[:examples]],
            shadow_only_examples=[example(r) for r in sorted(shadow_only, key=order)[:examples]],
            responsible=responsible,
            evaluation=evaluation,
            checks_compared=len(checks),
            checks_changed=sum(r.decision_changed for r in checks),
        )


# --- Turning it on -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ShadowSetting:
    """Shadow mode as configured: ``mode`` when on, ``problem`` when the
    configured proposal could not be loaded (shadow mode then stays off)."""

    mode: Optional[ShadowMode] = None
    problem: Optional[str] = None

    @property
    def requested(self) -> bool:
        return self.mode is not None or self.problem is not None


def shadow_from_env(environ: Mapping[str, str] = os.environ) -> ShadowSetting:
    """Off unless ``SHADOW_REGISTRY`` names a file. A proposal that cannot be
    loaded leaves shadow mode off and the live service unaffected."""
    path = environ.get(SHADOW_ENV, "").strip()
    if not path:
        return ShadowSetting()
    try:
        return ShadowSetting(mode=ShadowMode(load_shadow_registry(path)))
    except ShadowRegistryError as exc:
        logger.error("Shadow mode is off: %s", exc)
        return ShadowSetting(problem=str(exc))
