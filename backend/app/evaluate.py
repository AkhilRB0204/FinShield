"""Measure the transaction detector against labelled synthetic data.

``evaluate`` and ``sweep`` are plain functions: they take a rule registry (or
weight overrides) and datasets, run in-process, write nothing, and return
metrics. A tuning agent can call them to check a proposed weight change.

The ground truth is ``Transaction.is_fraud``, which exists only for this
purpose and is never shown to users.

Two measures, because they answer different questions:

- **Episode recall.** Each fraud customer in a generated dataset has exactly one
  fraud episode: a burst of related transactions. An episode counts as caught if
  any of its transactions scores at or above the threshold, because one flag is
  enough to put the customer's account in front of a reviewer.
- **False positives.** Legitimate transactions scoring at or above the
  threshold. Every one is a customer bothered for nothing.

These numbers describe synthetic data built around the patterns the rules were
written for. They show the rules do what they were designed to do; they are not
an estimate of performance on real fraud.

Run the default sweep from ``backend/``::

    python -m app.evaluate

The CI gate, and the deliberate way to record a new baseline::

    python -m app.evaluate --check-baseline    # exit 1 if recall drops or false positives rise
    python -m app.evaluate --update-baseline   # rewrite evaluation/baseline.json, then commit it
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from .detection import assess_all
from .generator import generate_dataset
from .models import Transaction, UserProfile
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig, with_weights

Dataset = tuple[list[UserProfile], list[Transaction]]
Registry = Mapping[str, RuleConfig]

DEFAULT_SEEDS: tuple[int, ...] = (42, 7, 1234, 2026, 99)
DEFAULT_THRESHOLDS: tuple[float, ...] = (20, 25, 30, 35, 40, 45, 50)


@dataclass(frozen=True)
class Metrics:
    threshold: float
    episodes: int
    episodes_caught: int
    legitimate: int
    false_positives: int
    fraud_transactions: int
    fraud_transactions_flagged: int

    @property
    def episode_recall(self) -> float:
        return self.episodes_caught / self.episodes if self.episodes else 0.0

    @property
    def false_positive_rate(self) -> float:
        return self.false_positives / self.legitimate if self.legitimate else 0.0

    @property
    def transaction_recall(self) -> float:
        return self.fraud_transactions_flagged / self.fraud_transactions if self.fraud_transactions else 0.0


def generated_datasets(seeds: Iterable[int] = DEFAULT_SEEDS) -> list[Dataset]:
    """One generated dataset per seed, with the generator's default settings."""
    return [generate_dataset(seed=seed) for seed in seeds]


def _registry(registry: Optional[Registry], weights: Optional[Mapping[str, float]]) -> Registry:
    base = RULES if registry is None else registry
    return with_weights(weights, base) if weights else base


def _scored(datasets: Sequence[Dataset], registry: Registry) -> list[tuple[list[Transaction], list[float]]]:
    """Every transaction's score, computed once and reused across thresholds."""
    runs = []
    for profiles, transactions in datasets:
        assessments = assess_all(transactions, profiles, registry)
        runs.append((transactions, [a.risk_score for a in assessments]))
    return runs


def _measure(runs: Sequence[tuple[list[Transaction], list[float]]], threshold: float) -> Metrics:
    episodes = caught = legitimate = false_positives = fraud = fraud_flagged = 0
    for transactions, scores in runs:
        flagged_by_episode: dict[str, bool] = defaultdict(bool)
        for txn, score in zip(transactions, scores):
            hit = score >= threshold
            if txn.is_fraud:
                fraud += 1
                fraud_flagged += hit
                # One episode per fraud customer per dataset.
                flagged_by_episode[txn.user_id] |= hit
            else:
                legitimate += 1
                false_positives += hit
        episodes += len(flagged_by_episode)
        caught += sum(flagged_by_episode.values())
    return Metrics(
        threshold=threshold,
        episodes=episodes,
        episodes_caught=caught,
        legitimate=legitimate,
        false_positives=false_positives,
        fraud_transactions=fraud,
        fraud_transactions_flagged=fraud_flagged,
    )


def evaluate(
    registry: Optional[Registry] = None,
    *,
    weights: Optional[Mapping[str, float]] = None,
    threshold: float = REVIEW_THRESHOLD,
    datasets: Optional[Sequence[Dataset]] = None,
) -> Metrics:
    """Metrics for one registry at one threshold.

    ``weights`` overrides individual rule weights on top of ``registry`` without
    modifying it. ``datasets`` defaults to the five standard seeded datasets.
    """
    data = generated_datasets() if datasets is None else datasets
    return _measure(_scored(data, _registry(registry, weights)), threshold)


def sweep(
    thresholds: Iterable[float] = DEFAULT_THRESHOLDS,
    registry: Optional[Registry] = None,
    *,
    weights: Optional[Mapping[str, float]] = None,
    datasets: Optional[Sequence[Dataset]] = None,
) -> list[Metrics]:
    """Metrics at each threshold. Scores are computed once and reused."""
    data = generated_datasets() if datasets is None else datasets
    runs = _scored(data, _registry(registry, weights))
    return [_measure(runs, t) for t in thresholds]


def format_table(results: Sequence[Metrics]) -> str:
    lines = [
        f"{'Threshold':>9}  {'Episodes caught':>17}  {'Recall':>7}  {'False positives':>22}",
    ]
    for m in results:
        marker = "  <- current" if m.threshold == REVIEW_THRESHOLD else ""
        lines.append(
            f"{m.threshold:>9g}  {m.episodes_caught:>7} of {m.episodes:<6}  {m.episode_recall:>6.1%}  "
            f"{m.false_positives:>6} of {m.legitimate:<6} {m.false_positive_rate:>6.2%}{marker}"
        )
    return "\n".join(lines)


# --- Baseline gate ------------------------------------------------------------------------
#
# CI runs ``python -m app.evaluate --check-baseline``: it fails when episode recall
# drops or false positives rise against ``evaluation/baseline.json``. The baseline
# changes only when someone runs ``--update-baseline`` and commits the result, so an
# improvement is recorded on purpose and a regression is never absorbed silently.
# Comparisons use the integer counts, never rounded percentages.

BASELINE_PATH = Path(__file__).resolve().parents[1] / "evaluation" / "baseline.json"


def baseline_record(metrics: Metrics, seeds: Sequence[int] = DEFAULT_SEEDS) -> dict[str, Any]:
    """The baseline file's contents for ``metrics``. ``episode_recall`` and
    ``false_positive_rate`` are for people reading the file; the gate compares counts."""
    return {
        "seeds": list(seeds),
        "threshold": metrics.threshold,
        "episodes": metrics.episodes,
        "episodes_caught": metrics.episodes_caught,
        "episode_recall": metrics.episode_recall,
        "legitimate": metrics.legitimate,
        "false_positives": metrics.false_positives,
        "false_positive_rate": metrics.false_positive_rate,
    }


class BaselineError(ValueError):
    pass


_BASELINE_FIELDS = {"seeds": list, "threshold": (int, float), "episodes": int, "episodes_caught": int, "legitimate": int, "false_positives": int}


def read_baseline(path: Path = BASELINE_PATH) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BaselineError(f"No baseline at {path}. Create one with: python -m app.evaluate --update-baseline") from None
    except json.JSONDecodeError as exc:
        raise BaselineError(f"The baseline at {path} is not valid JSON ({exc.msg}).") from None
    if not isinstance(data, dict):
        raise BaselineError(f"The baseline at {path} must be a JSON object.")
    for name, kind in _BASELINE_FIELDS.items():
        value = data.get(name)
        if isinstance(value, bool) or not isinstance(value, kind):
            raise BaselineError(f"The baseline at {path} has no valid '{name}'.")
    return data


def write_baseline(record: Mapping[str, Any], path: Path = BASELINE_PATH) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


@dataclass(frozen=True)
class GateResult:
    passed: bool
    failures: tuple[str, ...]
    improvements: tuple[str, ...]
    table: str


def _recall_text(caught: int, episodes: int) -> str:
    return f"{caught} of {episodes} ({caught / episodes:.1%})" if episodes else f"{caught} of {episodes}"


def _change(worse: bool, better: bool) -> str:
    return "worse" if worse else "better" if better else "unchanged"


def compare_to_baseline(baseline: Mapping[str, Any], current: Metrics, seeds: Sequence[int] = DEFAULT_SEEDS) -> GateResult:
    """Pass unless episode recall dropped or false positives rose. Recall is
    compared as an exact fraction (caught / episodes), by cross-multiplying."""
    b_caught, b_episodes = baseline["episodes_caught"], baseline["episodes"]
    # caught/episodes < b_caught/b_episodes, without floating point.
    recall_worse = current.episodes_caught * b_episodes < b_caught * current.episodes
    recall_better = current.episodes_caught * b_episodes > b_caught * current.episodes
    fp_worse = current.false_positives > baseline["false_positives"]
    fp_better = current.false_positives < baseline["false_positives"]

    failures: list[str] = []
    if list(seeds) != list(baseline["seeds"]):
        failures.append(
            f"the seeds changed from {baseline['seeds']} to {list(seeds)}; if that is deliberate, "
            "run python -m app.evaluate --update-baseline and commit the result"
        )
    if current.threshold != baseline["threshold"]:
        failures.append(
            f"the review threshold changed from {baseline['threshold']:g} to {current.threshold:g}; if that is "
            "deliberate, run python -m app.evaluate --update-baseline and commit the result"
        )
    if recall_worse:
        failures.append(
            f"episode recall dropped from {_recall_text(b_caught, b_episodes)} "
            f"to {_recall_text(current.episodes_caught, current.episodes)}"
        )
    if fp_worse:
        failures.append(f"false positives rose from {baseline['false_positives']} to {current.false_positives}")

    improvements = []
    if recall_better:
        improvements.append("episode recall")
    if fp_better:
        improvements.append("false positives")

    table = "\n".join([
        "| Measure | Baseline | Current | Change |",
        "|---|---|---|---|",
        f"| Episode recall | {_recall_text(b_caught, b_episodes)} | "
        f"{_recall_text(current.episodes_caught, current.episodes)} | {_change(recall_worse, recall_better)} |",
        f"| False positives | {baseline['false_positives']} of {baseline['legitimate']} | "
        f"{current.false_positives} of {current.legitimate} | {_change(fp_worse, fp_better)} |",
        f"| Review threshold | {baseline['threshold']:g} | {current.threshold:g} | "
        f"{'changed' if current.threshold != baseline['threshold'] else 'unchanged'} |",
    ])
    return GateResult(not failures, tuple(failures), tuple(improvements), table)


def _annotate(level: str, message: str) -> None:
    """A GitHub Actions annotation, so the reason shows on the run's summary page."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{level} title=Evaluation gate::{message}")


def check_baseline(path: Path = BASELINE_PATH) -> int:
    """Print the before/after table and return the exit code: 0 to pass, 1 to fail."""
    seeds = ", ".join(map(str, DEFAULT_SEEDS))
    print(f"## Evaluation gate\n\nSeeds {seeds} (synthetic data). Baseline: `{_display_path(path)}`.\n")
    try:
        baseline = read_baseline(path)
    except BaselineError as exc:
        print(f"**FAIL.** {exc}")
        _annotate("error", str(exc))
        return 1
    result = compare_to_baseline(baseline, evaluate(threshold=baseline["threshold"]))
    print(result.table + "\n")
    if not result.passed:
        for failure in result.failures:
            print(f"**FAIL:** {failure}.")
            _annotate("error", failure[0].upper() + failure[1:] + ".")
        return 1
    print("**PASS:** episode recall did not drop and false positives did not rise.")
    if result.improvements:
        note = (
            f"Better than the baseline on {' and '.join(result.improvements)}. To record it, run "
            "python -m app.evaluate --update-baseline and commit backend/evaluation/baseline.json."
        )
        print(f"\n{note}")
        _annotate("notice", note)
    return 0


def update_baseline(path: Path = BASELINE_PATH) -> int:
    """Rewrite the baseline from a fresh evaluation, showing what changes."""
    current = evaluate()
    try:
        old = read_baseline(path)
    except BaselineError:
        old = None
    if old is not None:
        result = compare_to_baseline(old, current)
        print(result.table + "\n")
        for failure in result.failures:
            print(f"Warning: {failure}. Recording it anyway, because --update-baseline was asked for.")
    write_baseline(baseline_record(current), path)
    print(
        f"Wrote {_display_path(path)}: {current.episodes_caught} of {current.episodes} episodes caught, "
        f"{current.false_positives} of {current.legitimate} false positives at threshold {current.threshold:g}.\n"
        "Commit it to record this as the new baseline."
    )
    return 0


def _display_path(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(__file__).resolve().parents[2]))
    except ValueError:
        return str(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evaluate", description="Measure the transaction detector.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-baseline", action="store_true", help="fail if recall drops or false positives rise against the baseline")
    mode.add_argument("--update-baseline", action="store_true", help="rewrite the baseline from a fresh evaluation, on purpose")
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.check_baseline:
        return check_baseline(args.baseline)
    if args.update_baseline:
        return update_baseline(args.baseline)
    print(f"Seeds: {', '.join(map(str, DEFAULT_SEEDS))} (synthetic data)\n")
    print(format_table(sweep()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
