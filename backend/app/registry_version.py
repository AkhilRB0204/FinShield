"""Versions of the transaction rule registry.

A version id is a hash of everything in the registry that can change a decision:
each rule's weight, its params (thresholds, curves, lists) and whether it
corroborates; the review threshold; the score caps; the compound bonus; and the
risk-level cut-offs. Labels and descriptions are left out because they change
wording, not decisions. Numbers are normalised, so ``25`` and ``25.0`` give the
same id, and key order never matters.

The human label (``v1.0``, ``v1.1`` ...) comes from ``backend/rules_changelog.md``,
which records each version's id, date, what changed and why. A registry whose id
is not in the changelog is labelled "unreleased". CI runs
``python -m app.registry_version --check``, which fails until the changelog
records the current id.

The id covers the registry's data, not the rule code in ``detection.py``. A change
to rule logic keeps the id the same; replay still catches it, because it
re-scores with the current code (see ``replay.py``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import date
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from . import rules as registry_module
from .models import LEVEL_MIN_SCORES
from .rules import RULES, RuleConfig

CHANGELOG_PATH = Path(__file__).resolve().parents[1] / "rules_changelog.md"
UNRELEASED = "unreleased"
ID_LENGTH = 16

Registry = Mapping[str, RuleConfig]


def _canonical(value: Any) -> Any:
    """Plain JSON values with numbers as floats, enums as their values, tuples as
    lists and dict keys sorted (by ``json.dumps``)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        # An enum key by its value: str() of a str-enum gives "RiskLevel.HIGH" on
        # some Python versions and "high" on others, and the id must not depend on that.
        return {(k.value if isinstance(k, Enum) else str(k)): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    raise TypeError(f"Cannot version a registry value of type {type(value).__name__}")


def registry_snapshot(rules: Registry = RULES, review_threshold: Optional[float] = None) -> dict[str, Any]:
    """Everything in the registry that can change a decision, as plain data.
    The constants are read at call time, so a changed constant is seen."""
    threshold = registry_module.REVIEW_THRESHOLD if review_threshold is None else review_threshold
    return _canonical({
        "rules": {
            name: {"weight": cfg.weight, "params": cfg.params, "corroborates": cfg.corroborates}
            for name, cfg in rules.items()
        },
        "review_threshold": threshold,
        "max_score": registry_module.MAX_SCORE,
        "uncorroborated_max_score": registry_module.UNCORROBORATED_MAX_SCORE,
        "compound": {
            "bonus_per_flag": registry_module.COMPOUND_BONUS_PER_FLAG,
            "min_flags": registry_module.COMPOUND_MIN_FLAGS,
            "max_multiplier": registry_module.COMPOUND_MAX_MULTIPLIER,
        },
        "level_min_scores": {level: minimum for level, minimum in LEVEL_MIN_SCORES},
    })


def snapshot_id(snapshot: Mapping[str, Any]) -> str:
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()[:ID_LENGTH]


def version_id(rules: Registry = RULES, review_threshold: Optional[float] = None) -> str:
    return snapshot_id(registry_snapshot(rules, review_threshold))


# --- The changelog ---------------------------------------------------------------------

_HEADING = re.compile(r"^## (v\d+(?:\.\d+)*) \((\d{4}-\d{2}-\d{2})\)[ \t]*$", re.MULTILINE)
_ID_LINE = re.compile(rf"^Version id: `([0-9a-f]{{{ID_LENGTH}}})`", re.MULTILINE)


@dataclass(frozen=True)
class ChangelogEntry:
    label: str
    date: date
    version_id: str


class ChangelogError(ValueError):
    pass


def parse_changelog(text: str) -> list[ChangelogEntry]:
    """Entries in file order. Each ``## vX.Y (YYYY-MM-DD)`` section must carry
    exactly one ``Version id:`` line; labels and ids must be unique."""
    headings = list(_HEADING.finditer(text))
    entries: list[ChangelogEntry] = []
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        ids = _ID_LINE.findall(text, heading.end(), end)
        if len(ids) != 1:
            raise ChangelogError(f"{heading.group(1)} needs exactly one 'Version id: `...`' line; it has {len(ids)}.")
        entries.append(ChangelogEntry(heading.group(1), date.fromisoformat(heading.group(2)), ids[0]))
    for field in ("label", "version_id"):
        values = [getattr(e, field) for e in entries]
        repeated = sorted({v for v in values if values.count(v) > 1})
        if repeated:
            raise ChangelogError(f"The changelog repeats {field.replace('_', ' ')} {', '.join(repeated)}.")
    return entries


@lru_cache(maxsize=4)
def _labels(path: str) -> dict[str, str]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return {e.version_id: e.label for e in parse_changelog(text)}


def label_for(version: str, path: Path = CHANGELOG_PATH) -> str:
    """The changelog's label for a version id, or "unreleased"."""
    return _labels(str(path)).get(version, UNRELEASED)


@dataclass(frozen=True)
class RegistryVersion:
    version_id: str
    label: str
    snapshot: dict[str, Any]


def current_version(
    rules: Registry = RULES, review_threshold: Optional[float] = None, changelog: Path = CHANGELOG_PATH
) -> RegistryVersion:
    snapshot = registry_snapshot(rules, review_threshold)
    vid = snapshot_id(snapshot)
    return RegistryVersion(vid, label_for(vid, changelog), snapshot)


# --- Command line -----------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.registry_version", description="Show the rule registry's version.")
    parser.add_argument("--check", action="store_true", help="fail unless the changelog records the current version")
    parser.add_argument("--changelog", type=Path, default=CHANGELOG_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        version = current_version(changelog=args.changelog)
    except ChangelogError as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"Rule registry version id: {version.version_id}")
    print(f"Label: {version.label}")
    if version.label != UNRELEASED:
        return 0
    entries = parse_changelog(args.changelog.read_text(encoding="utf-8")) if args.changelog.exists() else []
    print(
        "\nThis version is not in the changelog. Add an entry to backend/rules_changelog.md, for example:\n\n"
        f"## {_next_label(entries)} ({date.today().isoformat()})\n\n"
        f"Version id: `{version.version_id}`\n\n"
        "What changed: ...\n\nWhy: ...\n"
    )
    return 1 if args.check else 0


def _next_label(entries: Sequence[ChangelogEntry]) -> str:
    if not entries:
        return "v1.0"
    major, _, minor = entries[-1].label[1:].partition(".")
    return f"v{major}.{int(minor or 0) + 1}"


if __name__ == "__main__":
    sys.exit(main())
