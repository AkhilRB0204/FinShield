"""PaySim shadow evaluation of the bank-wide new-payee signal.

Scores PaySim with the live rules plus two shadow-only rules (``SHADOW_RULES``):
*Large transfer for a new customer* and *Payee no one has paid before*. Live and
shadow are scored in the same pass, so "without the signal" is the live
registry on exactly the same rows. Nothing here changes a live decision.

    python -m app.paysim_shadow --tuning     # steps 1-400 at the 90th, 95th and 99th percentile baselines
    python -m app.paysim_shadow --freeze     # the design is final: record it before the held-out set
    python -m app.paysim_shadow --held-out   # once: scores steps 401 onward and writes the paysim.md section
    python -m app.paysim_shadow --render     # rewrite the paysim.md section from the saved numbers

Acceptance criteria, fixed before anything was measured (see ``FP_LIMIT``):
held-out recall improves on the live rules, and the false-positive rate over
ALL legitimate held-out transactions is at most 0.1%. Meeting them makes the
rule a candidate only: it stays in shadow mode until someone decides otherwise.
"""

from __future__ import annotations

import argparse
import copy
import json
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .external_eval import (
    BACKEND_DIR,
    DEFAULT_PATH,
    PEER_BASELINE_PATH,
    REPORT_PATH,
    Metrics,
    Source,
    evaluate,
)
from .registry_version import current_version
from .rules import PEER_TRANSFER_BASELINE, REVIEW_THRESHOLD, RULES, SHADOW_RULES, RuleConfig

Registry = Mapping[str, RuleConfig]

SHADOW_FREEZE_PATH = BACKEND_DIR / "evaluation" / "paysim_shadow_freeze.json"
SHADOW_RESULTS_PATH = BACKEND_DIR / "evaluation" / "paysim_shadow_results.json"

# The false-positive limit, proposed and fixed before measuring: at most 0.1% of
# ALL legitimate held-out transactions may be flagged. The live rules flag 0 of
# 443,937 legitimate held-out transactions and 1 of 28,067 on FinShield's own
# generated data, so a shadow rule must not raise review load by orders of
# magnitude; and FinShield serves people, for whom every flag is an interruption
# (0.1% is about one false flag every 33 months at 30 transactions a month).
FP_LIMIT = 0.001

SECTION_START = "<!-- shadow-new-payee:start -->"
SECTION_END = "<!-- shadow-new-payee:end -->"


class ShadowFreezeError(RuntimeError):
    """The shadow held-out run was refused; the message says why."""


def shadow_registry(peer_amount: Optional[float] = None, percentile: Optional[float] = None) -> dict[str, RuleConfig]:
    """The live rules plus ``SHADOW_RULES``. ``peer_amount`` replaces the peer
    baseline, for the tuning-set sensitivity runs only."""
    registry = {name: replace(cfg, params=copy.deepcopy(cfg.params)) for name, cfg in RULES.items()}
    for name, cfg in SHADOW_RULES.items():
        params = copy.deepcopy(cfg.params)
        if peer_amount is not None:
            params["peer_baseline"] = {**params["peer_baseline"], "amount": peer_amount, "percentile": percentile}
        registry[name] = replace(cfg, params=params)
    return registry


def _frozen_baseline(path: Path = PEER_BASELINE_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """The numbers the report needs from one ``evaluate`` run, both registries."""
    cur: Metrics = result["current"]
    base: Metrics = result["baseline"]["current"]
    t = result["transfers"]

    def side(m: Metrics, caught: int, fp_transfers: int) -> dict[str, Any]:
        return {
            "caught": m.true_positives, "fraud": m.fraud, "recall": m.recall,
            "false_positives": m.false_positives, "legitimate": m.legitimate,
            "false_positive_rate": m.false_positive_rate, "precision": m.precision,
            "transfers_caught": caught, "transfer_false_positives": fp_transfers,
        }

    return {
        "split": result["split"],
        "steps": list(result["steps"]),
        "registry_version": result["registry_version"],
        "baseline_registry_version": result["baseline"]["registry_version"],
        "differs_without_shadow_rule": result["baseline"]["differs_without_shadow_rule"],
        "with_signal": side(cur, t.get("caught", 0), t.get("false_positive", 0)),
        "without_signal": side(base, t.get("base_caught", 0), t.get("base_false_positive", 0)),
        "fraud_transfers": t.get("fraud", 0),
        "legitimate_transfers": t.get("legitimate", 0),
        "fraud_transfers_first_seen": t.get("fraud_first_seen", 0),
        "legitimate_transfers_first_seen": t.get("legitimate_first_seen", 0),
        "shadow_rules_fired": result["shadow_rules_fired"],
    }


def acceptance(summary: Mapping[str, Any], fp_limit: float = FP_LIMIT) -> dict[str, Any]:
    """The acceptance check on a held-out summary. Pure."""
    w, wo = summary["with_signal"], summary["without_signal"]
    legit_transfers = summary["legitimate_transfers"]
    return {
        "fp_limit": fp_limit,
        "recall_improves": w["caught"] > wo["caught"],
        "false_positive_rate": w["false_positive_rate"],
        "false_positives": w["false_positives"],
        "legitimate": w["legitimate"],
        "within_fp_limit": w["false_positive_rate"] <= fp_limit,
        "transfer_false_positive_rate": w["transfer_false_positives"] / legit_transfers if legit_transfers else 0.0,
        "live_unchanged": summary["differs_without_shadow_rule"] == 0,
        "meets_criteria": w["caught"] > wo["caught"] and w["false_positive_rate"] <= fp_limit,
    }


def tuning_runs(source: Source = DEFAULT_PATH, *, sample: Optional[int] = None) -> dict[str, Any]:
    """The tuning set (steps 1-400) at each frozen percentile. The 95th is the
    design; the 90th and 99th are sensitivity only. In-process; writes nothing."""
    frozen = _frozen_baseline()
    runs = {}
    for pct, amount in frozen["percentiles"].items():
        registry = shadow_registry(amount, int(pct))
        result = evaluate(source, sample=sample, split="tuning", rules=registry, baseline_rules=RULES)
        runs[pct] = {"peer_amount": amount, **_summary(result)}
    return {"baseline": frozen, "runs": runs}


def freeze_shadow_design(path: Path = SHADOW_FREEZE_PATH, today: Optional[date] = None) -> dict[str, Any]:
    """Record the shadow design before the held-out set is read. Refuses if the
    registry's peer baseline is not the frozen one, or if a used freeze exists."""
    frozen = _frozen_baseline()
    if PEER_TRANSFER_BASELINE["amount"] != frozen["percentiles"][str(frozen["chosen_percentile"])]:
        raise ShadowFreezeError("The registry's peer baseline is not the one frozen from the tuning steps.")
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if existing and existing.get("held_out_run_on"):
        raise ShadowFreezeError(f"The shadow design was already scored on the held-out set on {existing['held_out_run_on']}.")
    record = {
        "live_version": current_version(RULES).version_id,
        "shadow_version": current_version(shadow_registry()).version_id,
        "shadow_rules": {n: {"weight": c.weight, "params": c.params} for n, c in SHADOW_RULES.items()},
        "fp_limit": FP_LIMIT,
        "frozen_on": (today or date.today()).isoformat(),
        "held_out_run_on": None,
    }
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def run_held_out(source: Source = DEFAULT_PATH, freeze_path: Path = SHADOW_FREEZE_PATH, today: Optional[date] = None) -> dict[str, Any]:
    """Score the held-out set once with the frozen shadow design. The freeze is
    marked used before the first held-out row is read."""
    if not freeze_path.exists():
        raise ShadowFreezeError("No shadow design freeze. Run --tuning, then --freeze.")
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    if freeze.get("held_out_run_on"):
        raise ShadowFreezeError(f"The held-out set was already scored with this design on {freeze['held_out_run_on']}.")
    registry = shadow_registry()
    if current_version(registry).version_id != freeze["shadow_version"] or current_version(RULES).version_id != freeze["live_version"]:
        raise ShadowFreezeError("The rules changed after the shadow design was frozen.")
    freeze["held_out_run_on"] = (today or date.today()).isoformat()
    freeze_path.write_text(json.dumps(freeze, indent=2) + "\n", encoding="utf-8")
    # The harness's held-out gate needs the live design to have been frozen first.
    # This freeze recorded the live version (checked equal above) together with the
    # shadow rules, so it is the freeze that authorises this run; the older PaySim
    # freeze (FREEZE_PATH) belongs to the v1.1 Account drain design.
    result = evaluate(
        source, split="held-out", rules=registry, baseline_rules=RULES,
        frozen_version=freeze["live_version"],
    )
    summary = _summary(result)
    return {"summary": summary, "acceptance": acceptance(summary), "freeze": freeze}


# --- Report ---------------------------------------------------------------------------


def _pct(x: float, digits: int = 2) -> str:
    return f"{100 * x:.{digits}f}%"


def _row(name: str, side: Mapping[str, Any], legit_transfers: int) -> str:
    return (
        f"| {name} | {side['caught']:,} of {side['fraud']:,} ({_pct(side['recall'])}) | {_pct(side['precision'])} "
        f"| {side['false_positives']:,} of {side['legitimate']:,} ({_pct(side['false_positive_rate'], 3)}) "
        f"| {side['transfer_false_positives']:,} of {legit_transfers:,} "
        f"({_pct(side['transfer_false_positives'] / legit_transfers if legit_transfers else 0, 3)}) |"
    )


HEAD = (
    "| Registry | Fraud caught (recall) | Precision | Legitimate flagged, all (rate) | Legitimate transfers flagged (rate) |\n"
    "|---|---:|---:|---:|---:|"
)


def markdown(saved: Mapping[str, Any]) -> str:
    tuning, held = saved["tuning"], saved.get("held_out")
    base = tuning["baseline"]
    p95 = tuning["runs"]["95"]
    out = [
        SECTION_START,
        "## Shadow rule: payee no one has paid before (bank-wide)",
        "Built as a **shadow-only** design: two rules in `SHADOW_RULES` (`app/rules.py`), never in the live registry. "
        "Live decisions are unchanged: in every run below, the live and shadow scores differ only on rows where a "
        "shadow rule fired"
        + (f" ({held['summary']['differs_without_shadow_rule']} rows otherwise on the held-out set)." if held else "."),
        "- **Enrichment, not rule logic.** Before scoring, `app/enrichment.py` sets `destination_first_seen` on each "
        "transaction: true when no row in an earlier step sent money to that destination. Rules read that field and "
        "never see bank-wide state. Stores save it on the transaction and in each audit record, and replay uses the "
        "recorded value instead of recomputing it.\n"
        "- **Large transfer for a new customer** (20 points, cannot flag alone): a transfer from a customer with "
        "fewer than 10 earlier transactions, at or above the peer baseline.\n"
        "- **Payee no one has paid before** (15 points, never fires alone): a transfer that is large for the customer "
        "(Amount anomaly's test with 10 or more earlier transactions, the peer baseline with fewer) to a destination "
        "seen for the first time. Together the two reach 35, above the review threshold of 30.",
        "### Peer baseline",
        f"\"Similar customers\" are customers with fewer than {base['max_history']} earlier transactions at the time, "
        "the only similarity PaySim allows (it has no customer attributes). The baseline is the nearest-rank "
        f"percentile of their {base['transfers']:,} transfer amounts on **tuning steps 1 to 400 only**, computed "
        "without reading fraud labels and frozen in `evaluation/paysim_peer_baseline.json` before any shadow rule "
        "was measured. The 95th percentile is the design; the 90th and 99th are reported on the tuning set only, "
        "for sensitivity, and were not chosen between using held-out data.\n\n"
        "| Percentile | Amount |\n|---:|---:|\n"
        + "\n".join(f"| {p}th | {a:,.2f} |" for p, a in base["percentiles"].items())
        + "\n\nThe 99th percentile is exactly 10,000,000.00 because PaySim caps a single transfer at that amount, so "
        "that baseline only catches transfers at the cap.",
        "### Tuning set (steps 1 to 400)",
        HEAD + "\n" + _row("Live rules (without the signal)", p95["without_signal"], p95["legitimate_transfers"])
        + "\n" + "\n".join(
            _row(f"With the signal, {p}th percentile baseline" + (" (design)" if p == "95" else " (sensitivity)"),
                 r["with_signal"], r["legitimate_transfers"])
            for p, r in tuning["runs"].items()
        ),
    ]
    if held:
        s, a = held["summary"], held["acceptance"]
        out += [
            "### Held-out set (steps 401 onward), scored once",
            f"The shadow design was frozen in `evaluation/paysim_shadow_freeze.json` on {held['freeze']['frozen_on']} "
            f"(shadow registry `{held['freeze']['shadow_version']}`, live `{held['freeze']['live_version']}`) and "
            f"scored on the held-out set once, on {held['freeze']['held_out_run_on']}.\n\n"
            + HEAD + "\n" + _row("Live rules (without the signal)", s["without_signal"], s["legitimate_transfers"])
            + "\n" + _row("With the signal (95th percentile)", s["with_signal"], s["legitimate_transfers"]),
            "### Acceptance criteria (fixed before measuring)",
            f"- Held-out recall improves on the live rules: **{'yes' if a['recall_improves'] else 'no'}** "
            f"({s['with_signal']['caught']:,} caught against {s['without_signal']['caught']:,}).\n"
            f"- False-positive rate over all legitimate held-out transactions at most {_pct(a['fp_limit'], 1)}: "
            f"**{'yes' if a['within_fp_limit'] else 'no'}**, {a['false_positives']:,} of {a['legitimate']:,} "
            f"({_pct(a['false_positive_rate'], 3)}). Among legitimate transfers: "
            f"{s['with_signal']['transfer_false_positives']:,} of {s['legitimate_transfers']:,} "
            f"({_pct(a['transfer_false_positive_rate'], 3)}).\n"
            f"- **Verdict: {'meets both criteria' if a['meets_criteria'] else 'does not meet the criteria'}.** "
            "Either way it stays in shadow mode: meeting them makes it a candidate, not a live rule.",
            "### Read this before trusting the verdict",
            f"- **The same design fails the limit on the tuning set:** {p95['with_signal']['false_positives']:,} of "
            f"{p95['with_signal']['legitimate']:,} legitimate tuning transactions flagged "
            f"({_pct(p95['with_signal']['false_positive_rate'], 3)}, above {_pct(a['fp_limit'], 1)}). The held-out "
            "pass comes partly from the held-out period itself: it has far fewer legitimate transfers "
            f"({s['legitimate_transfers']:,} against {p95['legitimate_transfers']:,} on tuning) and a much higher "
            f"share of fraud, so precision is {_pct(s['with_signal']['precision'])} on held-out against "
            f"{_pct(p95['with_signal']['precision'])} on tuning. One held-out period is not evidence that the rate "
            "would stay under the limit at a bank.\n"
            "- **Without the signal** means the live registry at the time of the freeze "
            f"(`{held['freeze']['live_version']}`), scored in the same pass. It is newer than the v1.1 registry in "
            "the tables above, and on the held-out set it also catches nothing.\n"
            + "".join(
                f"- **A refused attempt on {r['on']}:** {r['reason']} It read {r['held_out_rows_read']} held-out rows; "
                "the freeze file keeps the record.\n"
                for r in held["freeze"].get("refused_attempts", [])
            ),
        ]
    t = held["summary"] if held else p95
    out += [
        "### Why some of the gain may be a simulator artifact",
        f"PaySim generates a fresh destination for every fraud: {t['fraud_transfers_first_seen']:,} of "
        f"{t['fraud_transfers']:,} fraud transfers {'on the held-out set' if held else 'on the tuning set'} went to "
        f"a destination never seen before, against {t['legitimate_transfers_first_seen']:,} of "
        f"{t['legitimate_transfers']:,} legitimate transfers. Real mule accounts are often older or reused, so a "
        "bank should expect this signal to separate fraud far less well than it does here.",
        SECTION_END,
    ]
    return "\n\n".join(out) + "\n"


def write_section(saved: Mapping[str, Any], path: Path = REPORT_PATH) -> None:
    """Replace (or append) the shadow section of paysim.md; the rest is untouched."""
    text = path.read_text(encoding="utf-8")
    section = markdown(saved)
    if SECTION_START in text:
        before, rest = text.split(SECTION_START, 1)
        after = rest.split(SECTION_END, 1)[1].lstrip("\n")
        text = before + section + ("\n" + after if after else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    path.write_text(text, encoding="utf-8")


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=lambda o: asdict(o) if hasattr(o, "__dataclass_fields__") else str(o)))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.paysim_shadow", description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--tuning", action="store_true")
    mode.add_argument("--freeze", action="store_true")
    mode.add_argument("--held-out", action="store_true")
    mode.add_argument("--render", action="store_true")
    parser.add_argument("--path", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    saved = json.loads(SHADOW_RESULTS_PATH.read_text(encoding="utf-8")) if SHADOW_RESULTS_PATH.exists() else {}
    try:
        if args.freeze:
            r = freeze_shadow_design()
            print(f"Shadow design frozen: {r['shadow_version']} (live {r['live_version']}).")
            return 0
        if args.tuning:
            saved["tuning"] = _jsonable(tuning_runs(args.path))
        elif args.held_out:
            if "tuning" not in saved:
                parser.error("Run --tuning first.")
            saved["held_out"] = _jsonable(run_held_out(args.path))
        SHADOW_RESULTS_PATH.write_text(json.dumps(saved, indent=2) + "\n", encoding="utf-8")
        write_section(saved)
        print(f"Wrote {SHADOW_RESULTS_PATH.name} and the shadow section of {REPORT_PATH.name}.")
        return 0
    except ShadowFreezeError as exc:
        print(f"Refused: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
