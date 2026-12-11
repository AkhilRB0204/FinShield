"""What a proposed registry would decide differently: ``python -m app.shadow_report``.

Reads the proposal from ``--registry``, else ``SHADOW_REGISTRY``, else the tuning
agent's ``evaluation/tuning_proposal.json``, and the store the API would serve
(``STORAGE``, ``SQLITE_PATH``). Prints the report and writes nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Optional, Sequence

from .evaluate import DEFAULT_SEEDS
from .shadow import (
    DEFAULT_EXAMPLES,
    DEFAULT_PROPOSAL_PATH,
    MAX_EXAMPLES,
    SHADOW_ENV,
    ShadowExample,
    ShadowMetrics,
    ShadowMode,
    ShadowRegistryError,
    ShadowSummary,
    load_shadow_registry,
)

_LEVELS = {"low": "Low", "medium": "Medium", "high": "High", "critical": "Critical"}


def _metrics(m: ShadowMetrics) -> str:
    return (
        f"{m.episodes_caught} of {m.episodes} episodes caught ({m.episode_recall:.1%}), "
        f"{m.false_positives} of {m.legitimate} false positives ({m.false_positive_rate:.3%})"
    )


def _example(e: ShadowExample) -> str:
    why = "; ".join(f"{c.indicator} {c.live_points:g} → {c.shadow_points:g} points" for c in e.responsible) or "no indicator's points changed"
    return (
        f"  - {e.transaction} ({e.customer}): live {e.live_risk_score:g} ({_LEVELS[e.live_risk_level.value]}), "
        f"shadow {e.shadow_risk_score:g} ({_LEVELS[e.shadow_risk_level.value]}). {why}."
    )


def format_report(s: ShadowSummary) -> str:
    out = [
        "Shadow report",
        f"Live rules:     {s.live_rules}, review threshold {s.live_threshold:g}",
        f"Shadowed rules: {s.shadow_rules} from {s.proposal_file}, review threshold {s.shadow_threshold:g}",
    ]
    if s.proposal_accepted is not None:
        out.append(f"Tuning agent's verdict: {'accepted' if s.proposal_accepted else 'not accepted'}")
    out += [f"Note: {n}" for n in s.notes]
    out.append("")
    out.append("Weight changes:")
    out += [f"  - {c.indicator}: {c.live_weight:g} → {c.shadow_weight:g}" for c in s.weight_changes] or ["  (none)"]
    out += [
        "",
        f"Transactions compared: {s.transactions_compared}",
        f"Decisions that would change: {s.decisions_changed}",
        f"  Flagged by both:        {s.flagged_by_both}",
        f"  Flagged by live only:   {s.flagged_by_live_only}",
        f"  Flagged by shadow only: {s.flagged_by_shadow_only}",
        f"Risk levels that would change: {s.risk_levels_changed}",
        f"Scores that would change: {s.scores_changed}",
    ]
    if s.responsible:
        out += ["", "Indicators behind the changed decisions (live only / shadow only):"]
        out += [f"  - {r.indicator}: {r.flagged_by_live_only} / {r.flagged_by_shadow_only}" for r in s.responsible]
    if s.live_only_examples:
        out += ["", "Flagged by live only, for example:"] + [_example(e) for e in s.live_only_examples]
    if s.shadow_only_examples:
        out += ["", "Flagged by shadow only, for example:"] + [_example(e) for e in s.shadow_only_examples]
    for ev in s.evaluation:
        out += ["", f"{ev.data}:", f"  Live:   {_metrics(ev.live)}", f"  Shadow: {_metrics(ev.shadow)}"]
    if s.checks_compared:
        out += ["", f"Checks shadowed this run: {s.checks_compared}, of which {s.checks_changed} would be decided differently"]
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None, repo=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.shadow_report",
        description="Compare a proposed registry with the live one. Writes nothing; never changes a decision.",
    )
    parser.add_argument("--registry", help=f"proposal or weights file (default: ${SHADOW_ENV}, else {DEFAULT_PROPOSAL_PATH.name})")
    parser.add_argument("--examples", type=int, default=DEFAULT_EXAMPLES, help=f"examples of each kind of change (0 to {MAX_EXAMPLES})")
    parser.add_argument("--no-seeds", action="store_true", help="skip the seeded datasets' recall and false positives")
    parser.add_argument("--json", action="store_true", help="print the summary as JSON, as GET /shadow/summary returns it")
    args = parser.parse_args(argv)
    if not 0 <= args.examples <= MAX_EXAMPLES:
        parser.error(f"--examples must be between 0 and {MAX_EXAMPLES}")

    path = args.registry or os.environ.get(SHADOW_ENV, "").strip() or DEFAULT_PROPOSAL_PATH
    if repo is None:
        from .replay import _repository

        repo = _repository()
    try:
        registry = load_shadow_registry(path, repo.rules, repo.review_threshold)
    except ShadowRegistryError as exc:
        print(exc, file=sys.stderr)
        return 1
    summary = ShadowMode(registry).summary(repo, examples=args.examples, seeds=() if args.no_seeds else DEFAULT_SEEDS)
    if args.json:
        print(json.dumps(summary.model_dump(mode="json"), indent=2))
    else:
        print(format_report(summary), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
