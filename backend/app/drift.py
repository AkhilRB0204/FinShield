"""Drift report: has what the transaction engine sees changed?

Compares the last ``window_days`` (7) of stored decisions with a baseline week:

- **Risk scores**, by the population stability index (PSI) over fixed score bins.
  PSI = sum over bins of (current - baseline) x ln(current / baseline), with each
  side's share of transactions in the bin. A bin empty on one side would make the
  logarithm infinite, so shares are floored at ``psi_floor`` first (a common
  convention; the floor is a setting below).
- **Indicator firing rates**: for each rule, the share of transactions it fired
  on. An indicator is flagged when its rate moved by more than
  ``max_rate_change`` (in absolute terms: 0.05 is 5 percentage points).

The current window ends at the latest stored transaction (or ``--end``); the
baseline is the 7 days before it (or the week from ``--baseline-start``). Reads
the store, calls no model, changes nothing, and writes only to standard output.

    python -m app.drift                         # text report
    python -m app.drift --json                  # the same numbers as JSON
    python -m app.drift --fail-on-drift         # exit 1 when anything is flagged (for a scheduled job)
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Iterable, Mapping, Optional, Sequence

from .rules import RULES, RuleConfig

# Settings, as data. Interpretation of PSI follows the usual reading:
# below 0.10 stable, 0.10 to 0.25 worth watching, 0.25 or more a real shift.
DRIFT_SETTINGS: dict[str, Any] = {
    "window_days": 7,
    "score_bins": [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100],  # the last bin includes 100
    "psi_floor": 0.0001,
    "psi_watch": 0.10,
    "psi_alert": 0.25,
    "max_rate_change": 0.05,
    "min_transactions": 50,  # per window; fewer and nothing is judged
}


@dataclass(frozen=True)
class Observation:
    """One stored decision: when the transaction happened, its score, and the
    rules that fired. No amount, merchant or customer is needed."""

    timestamp: datetime
    score: float
    rules: tuple[str, ...]


def bin_shares(scores: Sequence[float], edges: Sequence[float]) -> list[float]:
    """Each bin's share of ``scores``. Bins are [edge, next edge); the last one
    includes its upper edge."""
    counts = [0] * (len(edges) - 1)
    for s in scores:
        for i in range(len(counts)):
            upper_ok = s < edges[i + 1] or (i == len(counts) - 1 and s <= edges[i + 1])
            if edges[i] <= s and upper_ok:
                counts[i] += 1
                break
        else:
            raise ValueError(f"Score {s} is outside {edges[0]} to {edges[-1]}.")
    n = len(scores)
    return [c / n for c in counts] if n else [0.0] * len(counts)


def psi(baseline: Sequence[float], current: Sequence[float], floor: float = DRIFT_SETTINGS["psi_floor"]) -> float:
    """Population stability index between two lists of bin shares."""
    if len(baseline) != len(current):
        raise ValueError("Both sides need the same bins.")
    total = 0.0
    for b, c in zip(baseline, current):
        b, c = max(b, floor), max(c, floor)
        total += (c - b) * math.log(c / b)
    return total


def _window(obs: Sequence[Observation], start: datetime, end: datetime) -> list[Observation]:
    return [o for o in obs if start <= o.timestamp < end]


def drift_report(
    observations: Iterable[Observation],
    *,
    end: Optional[datetime] = None,
    baseline_start: Optional[datetime] = None,
    rules: Mapping[str, RuleConfig] = RULES,
    settings: Mapping[str, Any] = DRIFT_SETTINGS,
) -> dict[str, Any]:
    """The drift numbers. Pure: in-process, reads only ``observations``."""
    obs = sorted(observations, key=lambda o: o.timestamp)
    days = timedelta(days=settings["window_days"])
    if end is None:
        if not obs:
            raise ValueError("There are no stored decisions to compare.")
        end = obs[-1].timestamp + timedelta(microseconds=1)
    current_start = end - days
    baseline_start = baseline_start or current_start - days
    baseline_end = baseline_start + days
    if baseline_end > current_start:
        raise ValueError("The baseline week must end before the current window starts.")
    base, cur = _window(obs, baseline_start, baseline_end), _window(obs, current_start, end)

    enough = min(len(base), len(cur)) >= settings["min_transactions"]
    edges = settings["score_bins"]
    base_shares, cur_shares = bin_shares([o.score for o in base], edges), bin_shares([o.score for o in cur], edges)
    score_psi = psi(base_shares, cur_shares, settings["psi_floor"]) if enough else None

    indicators = []
    for name, cfg in rules.items():
        b = sum(name in o.rules for o in base) / len(base) if base else 0.0
        c = sum(name in o.rules for o in cur) / len(cur) if cur else 0.0
        change = c - b
        indicators.append({
            "rule": name, "label": cfg.label, "baseline_rate": b, "current_rate": c, "change": change,
            "flagged": enough and abs(change) > settings["max_rate_change"],
        })
    if score_psi is None:
        score_status = "not enough data"
    elif score_psi >= settings["psi_alert"]:
        score_status = "shifted"
    elif score_psi >= settings["psi_watch"]:
        score_status = "worth watching"
    else:
        score_status = "stable"
    flagged = [i for i in indicators if i["flagged"]]
    return {
        "settings": dict(settings),
        "baseline": {"start": baseline_start.isoformat(), "end": baseline_end.isoformat(), "transactions": len(base),
                     "score_shares": base_shares},
        "current": {"start": current_start.isoformat(), "end": end.isoformat(), "transactions": len(cur),
                    "score_shares": cur_shares},
        "enough_data": enough,
        "score_psi": score_psi,
        "score_status": score_status,
        "indicators": indicators,
        "flagged_indicators": [i["label"] for i in flagged],
        "drift": bool(flagged) or score_status == "shifted",
    }


def observations_from(repo: Any) -> list[Observation]:
    """Every stored decision, from any ``TransactionRepository``."""
    out = []
    for txn in repo.list_transactions():
        a = repo.get_assessment(txn.transaction_id)
        if a is not None:
            out.append(Observation(txn.timestamp, a.risk_score, tuple(f.rule for f in a.flags)))
    return out


def text_report(r: Mapping[str, Any]) -> str:
    s = r["settings"]
    lines = [
        "FinShield drift report",
        f"Baseline week: {r['baseline']['start'][:10]} to {r['baseline']['end'][:10]} "
        f"({r['baseline']['transactions']} transactions)",
        f"Current window: {r['current']['start'][:10]} to {r['current']['end'][:10]} "
        f"({r['current']['transactions']} transactions)",
        "",
    ]
    if not r["enough_data"]:
        lines.append(f"Not enough data: each window needs at least {s['min_transactions']} transactions. Nothing is judged.")
    else:
        lines.append(
            f"Risk scores: population stability index {r['score_psi']:.4f} ({r['score_status']}; "
            f"watch at {s['psi_watch']:g}, shifted at {s['psi_alert']:g})."
        )
    lines += ["", f"Indicator firing rates (flagged when the change exceeds {100 * s['max_rate_change']:g} percentage points):"]
    width = max(len(i["label"]) for i in r["indicators"]) if r["indicators"] else 10
    for i in r["indicators"]:
        mark = "  FLAGGED" if i["flagged"] else ""
        lines.append(
            f"  {i['label']:<{width}}  {100 * i['baseline_rate']:6.2f}% -> {100 * i['current_rate']:6.2f}%  "
            f"({100 * i['change']:+.2f} points){mark}"
        )
    lines += ["", "Drift: " + ("yes. " + ", ".join(r["flagged_indicators"]) if r["flagged_indicators"] else
                               ("yes, in the score distribution." if r["drift"] else "none found."))]
    return "\n".join(lines)


def _day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), time())


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.drift", description="Compare the last 7 days with a baseline week.")
    parser.add_argument("--end", help="end of the current window, YYYY-MM-DD (exclusive; default: after the latest transaction)")
    parser.add_argument("--baseline-start", help="first day of the baseline week, YYYY-MM-DD (default: the week before)")
    parser.add_argument("--max-rate-change", type=float, default=DRIFT_SETTINGS["max_rate_change"],
                        help="flag an indicator whose firing rate changes by more than this (0.05 = 5 points)")
    parser.add_argument("--json", action="store_true", help="print the numbers as JSON")
    parser.add_argument("--fail-on-drift", action="store_true", help="exit with status 1 when drift is found")
    args = parser.parse_args(argv)

    from .replay import _repository

    settings = {**DRIFT_SETTINGS, "max_rate_change": args.max_rate_change}
    report = drift_report(
        observations_from(_repository()),
        end=_day(args.end) if args.end else None,
        baseline_start=_day(args.baseline_start) if args.baseline_start else None,
        settings=settings,
    )
    print(json.dumps(report, indent=2) if args.json else text_report(report))
    return 1 if args.fail_on_drift and report["drift"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
