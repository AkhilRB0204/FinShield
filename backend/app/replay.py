"""Replay a recorded decision against the current rules.

``replay`` takes an audit record, re-scores the same transaction with the
current registry and code, and lines the two up: score, level, whether it is
flagged, each indicator's points, and every registry setting that differs
between the version the decision was made with and the current one.

When the two registry versions are the same but the scores differ, the
difference came from somewhere the version does not cover: the rule code, or
the customer's history. ``Replay.explain_difference`` says so.

Run from ``backend/``::

    python -m app.replay --transaction txn_000123

The command reads the store the API would use (``STORAGE``, ``SQLITE_PATH``).
A store built in memory is scored when it starts, with the current rules, so
its records always match them; replay shows differences once records outlive a
rule change.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from . import rules as registry_module
from .detection import assess, category_label
from .models import AuditRecord, RiskAssessment
from .registry_version import RegistryVersion, current_version, label_for
from .rules import RULES, RuleConfig

Registry = Mapping[str, RuleConfig]

# Readable names for registry settings outside the rules. Rule params are named
# from their keys (see ``setting_label``).
_SETTING_LABELS = {
    ("review_threshold",): "Review threshold",
    ("max_score",): "Maximum score",
    ("uncorroborated_max_score",): "Cap when only purchase-detail rules fire",
    ("compound", "bonus_per_flag"): "Compound bonus per flag",
    ("compound", "min_flags"): "Flags needed for the compound bonus",
    ("compound", "max_multiplier"): "Largest compound multiplier",
    ("level_min_scores", "medium"): "Lowest medium score",
    ("level_min_scores", "high"): "Lowest high score",
    ("level_min_scores", "critical"): "Lowest critical score",
}


def rule_label(rule: str, rules: Registry = RULES) -> str:
    """The rule's label; for a rule no longer in the registry, its key made readable."""
    return rules[rule].label if rule in rules else _readable(rule)


def _readable(key: str) -> str:
    words = key.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def _value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}" if value == int(value) and abs(value) < 1e15 else repr(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, separators=(", ", ": "))
    return str(value)


@dataclass(frozen=True)
class RegistryChange:
    """One registry setting that differs between two versions. ``rule`` is the
    rule key it belongs to, or ``None`` for a setting outside the rules."""

    rule: Optional[str]
    setting: str
    before: str
    after: str


def registry_changes(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[RegistryChange]:
    """Every setting that differs, rules first in name order, then the rest."""
    changes: list[RegistryChange] = []
    old_rules, new_rules = before.get("rules", {}), after.get("rules", {})
    for rule in sorted(set(old_rules) | set(new_rules)):
        old, new = old_rules.get(rule), new_rules.get(rule)
        if old is None:
            changes.append(RegistryChange(rule, "Rule", "not in the registry", "added"))
            continue
        if new is None:
            changes.append(RegistryChange(rule, "Rule", "in the registry", "removed"))
            continue
        if old["weight"] != new["weight"]:
            changes.append(RegistryChange(rule, "Weight", _value(old["weight"]), _value(new["weight"])))
        if old["corroborates"] != new["corroborates"]:
            changes.append(
                RegistryChange(rule, "Counts as an independent signal", _value(old["corroborates"]), _value(new["corroborates"]))
            )
        for key in sorted(set(old["params"]) | set(new["params"])):
            a, b = old["params"].get(key, "not set"), new["params"].get(key, "not set")
            if a != b:
                changes.append(RegistryChange(rule, _readable(key), _value(a), _value(b)))
    for path, label in _SETTING_LABELS.items():
        a, b = _get(before, path), _get(after, path)
        if a != b:
            changes.append(RegistryChange(None, label, _value(a), _value(b)))
    return changes


def _get(snapshot: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = snapshot
    for key in path:
        value = value.get(key, "not set") if isinstance(value, Mapping) else "not set"
    return value


@dataclass(frozen=True)
class IndicatorComparison:
    rule: str
    # "unchanged", "changed", "now fires" or "no longer fires".
    status: str
    original_points: Optional[float]
    current_points: Optional[float]
    original_weight: Optional[float]
    current_weight: Optional[float]
    original_severity: Optional[float]
    current_severity: Optional[float]


@dataclass(frozen=True)
class Replay:
    original: AuditRecord
    current: RiskAssessment
    current_version: RegistryVersion
    current_threshold: float
    # ``None`` when the store kept no snapshot of the original version.
    registry_changes: Optional[tuple[RegistryChange, ...]]
    indicators: tuple[IndicatorComparison, ...]

    @property
    def same_registry(self) -> bool:
        return self.original.registry_version == self.current_version.version_id

    @property
    def current_flagged(self) -> bool:
        return self.current.risk_score >= self.current_threshold

    @property
    def score_changed(self) -> bool:
        return self.original.risk_score != self.current.risk_score

    @property
    def level_changed(self) -> bool:
        return self.original.risk_level != self.current.risk_level

    @property
    def flagged_changed(self) -> bool:
        return self.original.flagged_for_review != self.current_flagged

    @property
    def differs(self) -> bool:
        return (
            self.score_changed or self.level_changed or self.flagged_changed
            or any(i.status != "unchanged" for i in self.indicators)
        )

    def explain_difference(self) -> str:
        if not self.differs:
            return "The current rules make the same decision."
        if self.same_registry:
            return (
                "The registry is the same version, so the difference comes from outside it: "
                "a change in the rule code or in the customer's history."
            )
        if self.registry_changes is None:
            return "The rules changed since this decision; the store kept no copy of the original version to compare."
        return "The decision changed because the rules changed; the settings that differ are listed."


def compare_indicators(original: AuditRecord, current: RiskAssessment) -> list[IndicatorComparison]:
    """Every indicator that fired in either decision: the original's in their
    order, then any that fire only now. Points are compared exactly."""
    now = {f.rule: f for f in current.flags}
    before = {f.rule: f for f in original.flags}
    out: list[IndicatorComparison] = []
    for rule in [f.rule for f in original.flags] + [f.rule for f in current.flags if f.rule not in before]:
        a, b = before.get(rule), now.get(rule)
        if a is None:
            status = "now fires"
        elif b is None:
            status = "no longer fires"
        else:
            same = (a.points, a.weight, a.severity) == (b.points, b.weight, b.severity)
            status = "unchanged" if same else "changed"
        out.append(IndicatorComparison(
            rule, status,
            a.points if a else None, b.points if b else None,
            a.weight if a else None, b.weight if b else None,
            a.severity if a else None, b.severity if b else None,
        ))
    return out


def replay(record: AuditRecord, repo, rules: Registry = RULES, review_threshold: Optional[float] = None) -> Replay:
    """Re-score ``record``'s transaction with ``rules`` (by default the current
    registry) and compare. Writes nothing."""
    threshold = registry_module.REVIEW_THRESHOLD if review_threshold is None else review_threshold
    txn = repo.get_transaction(record.transaction_id)
    profile = repo.get_profile(txn.user_id) if txn is not None else None
    if txn is None or profile is None:
        raise KeyError(record.transaction_id)
    # Bank-wide enrichment is taken from the record, not recomputed: the bank's
    # state has moved on since, and the decision was made with this value.
    if txn.destination_first_seen != record.destination_first_seen:
        txn = txn.model_copy(update={"destination_first_seen": record.destination_first_seen})
    current = assess(txn, profile, repo.get_user_transactions(txn.user_id), rules)
    version = current_version(rules, threshold)
    old_snapshot = repo.get_registry_snapshot(record.registry_version)
    changes = None if old_snapshot is None else tuple(registry_changes(old_snapshot, version.snapshot))
    return Replay(record, current, version, threshold, changes, tuple(compare_indicators(record, current)))


def version_text(version_id: str, recorded_label: str) -> str:
    """The changelog's label now, falling back to the label recorded with it."""
    label = label_for(version_id)
    if label == "unreleased":
        label = recorded_label
    return f"{label} ({version_id})"


# --- Command line ---------------------------------------------------------------------------


def _num(value: Optional[float]) -> str:
    return "" if value is None else repr(value)


def format_replay(result: Replay, txn, rules: Registry = RULES) -> str:
    o, c = result.original, result.current
    mark = lambda changed: "  <- changed" if changed else ""  # noqa: E731
    number = txn.transaction_id.removeprefix("txn_")
    customer = txn.user_id.replace("user_", "Customer ")
    rows = [
        f"Transaction {number}: {txn.merchant}, ${txn.amount:,.2f}, {category_label(txn.category)}, "
        f"{txn.city}, {txn.state}, {txn.timestamp:%Y-%m-%d %H:%M}; {customer}",
        "",
        f"{'':<22}{'Original decision':<34}{'Current rules':<34}",
        f"{'Rules':<22}{version_text(o.registry_version, o.registry_label):<34}"
        f"{version_text(result.current_version.version_id, result.current_version.label):<34}{mark(not result.same_registry)}",
        f"{'Recorded':<22}{o.recorded_at:%Y-%m-%d %H:%M:%S} UTC{'':<11}{'now (not recorded)':<34}",
        f"{'Risk score':<22}{_num(o.risk_score):<34}{_num(c.risk_score):<34}{mark(result.score_changed)}",
        f"{'Level':<22}{o.risk_level.value.capitalize():<34}{c.risk_level.value.capitalize():<34}{mark(result.level_changed)}",
        f"{'Flagged for review':<22}{_value(o.flagged_for_review):<34}{_value(result.current_flagged):<34}{mark(result.flagged_changed)}",
        f"{'Explanation':<22}{ {'model': 'Language model', 'template': 'Template'}.get(o.explanation_source, 'None shown'):<34}",
        "",
        "Indicators (points = weight x severity)",
    ]
    if not result.indicators:
        rows.append("  None fired in either decision.")
    for i in result.indicators:
        before = f"{_num(i.original_points)} = {_num(i.original_weight)} x {_num(i.original_severity)}" if i.original_points is not None else "did not fire"
        after = f"{_num(i.current_points)} = {_num(i.current_weight)} x {_num(i.current_severity)}" if i.current_points is not None else "does not fire"
        rows.append(f"  {rule_label(i.rule, rules):<20}{before:<34}{after:<34}{'' if i.status == 'unchanged' else '  <- ' + i.status}")
    rows += ["", "Registry settings that differ between the two versions"]
    if result.registry_changes is None:
        rows.append("  Unknown: the store kept no copy of the original version.")
    elif not result.registry_changes:
        rows.append("  None.")
    for change in result.registry_changes or ():
        where = rule_label(change.rule, rules) + ": " if change.rule else ""
        rows.append(f"  {where}{change.setting}: {change.before} -> {change.after}")
    rows += ["", result.explain_difference()]
    return "\n".join(rows)


def _repository():
    from .repository import InMemoryRepository
    from .sql_repository import SqliteRepository

    storage = os.environ.get("STORAGE", "sqlite").strip().lower()
    if storage == "memory":
        return InMemoryRepository.from_generated()
    if storage == "sqlite":
        return SqliteRepository.from_generated(path=os.environ.get("SQLITE_PATH", ":memory:"))
    raise SystemExit(f"Unknown STORAGE {storage!r}: use 'sqlite' or 'memory'.")


def main(argv: Optional[Sequence[str]] = None, repo=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.replay", description="Replay a recorded decision with the current rules.")
    parser.add_argument("--transaction", required=True, help="transaction id, such as txn_000123 or 000123")
    args = parser.parse_args(argv)

    repo = repo or _repository()
    tid = args.transaction if args.transaction.startswith("txn_") else f"txn_{args.transaction}"
    trail = repo.list_audit(tid)
    txn = repo.get_transaction(tid)
    if txn is None or not trail:
        print(f"No recorded decision for transaction {args.transaction}.")
        return 1
    print(format_replay(replay(trail[0], repo), txn))
    if len(trail) > 1:
        print(f"\n{len(trail)} records in this transaction's audit trail; the first, the original decision, is replayed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
