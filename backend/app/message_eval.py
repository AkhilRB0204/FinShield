"""Evaluate the message detector on a labelled set of synthetic messages.

The set is in ``backend/evaluation/messages/``: ``scams.jsonl`` and
``legitimate.jsonl``, one message per line with an id, a type, a split and the
text. Every message was written for this evaluation (fictional 555-01xx numbers,
example.com links) and none is a real message.

Each type is split in half. Rules are designed against the ``design`` half; the
``held-out`` half is scored once, after the design is final, so that it measures
wording the rules were not written against. One author wrote both halves, so
even held-out numbers are somewhat optimistic.

``evaluate_messages`` is a plain function: it takes a registry and a split and
returns metrics, writing nothing. Run from ``backend/``::

    python -m app.message_eval --split design     # print design-half numbers
    python -m app.message_eval --report           # before and after, both halves: writes evaluation/messages.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .message_detection import assess_message
from .message_rules import MESSAGE_RULES, REVIEW_THRESHOLD
from .rules import RuleConfig

Registry = Mapping[str, RuleConfig]

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = BACKEND_DIR / "evaluation" / "messages"
BEFORE_PATH = DATA_DIR / "registry_before.json"
REPORT_PATH = BACKEND_DIR / "evaluation" / "messages.md"
SPLITS = ("design", "held-out", "all")

SCAM_TYPE_LABELS = {
    "impostor_family": "Impostor family or new number",
    "bank_government_impersonation": "Bank, government or company impersonation",
    "safe_account": "Safe-account transfer",
    "refund_overpayment": "Refund or overpayment",
    "job_task_deposit": "Job or task requiring a deposit",
    "romance_emergency": "Romance or emergency money request",
    "tech_support_callback": "Tech-support callback",
    "threat_urgency": "Threat of arrest, closure or exposure",
    "payment_channel_stranger": "Gift card, wire, crypto or payment app to a stranger",
}
LEGITIMATE_TYPE_LABELS = {
    "verification_code": "Verification code",
    "bank_alert": "Bank purchase or security alert",
    "delivery_confirmation": "Delivery confirmation",
    "appointment_reminder": "Appointment reminder",
    "payroll_deposit": "Payroll or deposit notice",
    "friend_payback": "Friend asking to be paid back",
    "work_urgency": "Urgent work message",
    "family_new_number": "Family member on a new number, no request for money",
    "official_notice": "Official notice with no request",
}


@dataclass(frozen=True)
class LabelledMessage:
    id: str
    type: str
    split: str
    text: str
    scam: bool


def load_messages(data_dir: Path = DATA_DIR) -> list[LabelledMessage]:
    out = []
    for name, scam in (("scams.jsonl", True), ("legitimate.jsonl", False)):
        for line in (data_dir / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                out.append(LabelledMessage(row["id"], row["type"], row["split"], row["text"], scam))
    return out


def registry_to_json(rules: Registry) -> dict[str, Any]:
    return {name: asdict(cfg) for name, cfg in rules.items()}


def registry_from_json(data: Mapping[str, Any]) -> dict[str, RuleConfig]:
    return {name: RuleConfig(**cfg) for name, cfg in data.items()}


def load_before(path: Path = BEFORE_PATH) -> dict[str, RuleConfig]:
    return registry_from_json(json.loads(path.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class TypeResult:
    type: str
    label: str
    scam: bool
    messages: int
    flagged: int

    @property
    def rate(self) -> float:
        return self.flagged / self.messages if self.messages else 0.0


def evaluate_messages(
    rules: Registry = MESSAGE_RULES,
    *,
    split: str = "all",
    threshold: float = REVIEW_THRESHOLD,
    messages: Optional[Sequence[LabelledMessage]] = None,
) -> dict[str, Any]:
    """Score the labelled messages in ``split`` with ``rules``. Writes nothing.

    A message is flagged when its score is at or above ``threshold``. Returns
    overall recall, precision and false-positive rate, the flagged share per
    scam type (recall) and per legitimate type (false positives), and every
    message's score."""
    if split not in SPLITS:
        raise ValueError(f"split must be one of {SPLITS}")
    data = [m for m in (load_messages() if messages is None else messages) if split == "all" or m.split == split]
    counts: Counter[tuple[str, bool]] = Counter()
    flagged: Counter[tuple[str, bool]] = Counter()
    scores = []
    for m in data:
        a = assess_message(m.text, rules)
        hit = a.risk_score >= threshold
        counts[(m.type, m.scam)] += 1
        flagged[(m.type, m.scam)] += hit
        scores.append({"id": m.id, "type": m.type, "scam": m.scam, "score": a.risk_score,
                       "labels": [rules[f.rule].label for f in a.flags]})
    tp = sum(n for (_, scam), n in flagged.items() if scam)
    fp = sum(n for (_, scam), n in flagged.items() if not scam)
    scams = sum(n for (_, scam), n in counts.items() if scam)
    legit = sum(n for (_, scam), n in counts.items() if not scam)

    def rows(labels: Mapping[str, str], scam: bool) -> list[TypeResult]:
        return [TypeResult(t, label, scam, counts[(t, scam)], flagged[(t, scam)]) for t, label in labels.items() if counts[(t, scam)]]

    return {
        "split": split,
        "threshold": threshold,
        "scams": scams,
        "legitimate": legit,
        "true_positives": tp,
        "false_positives": fp,
        "recall": tp / scams if scams else 0.0,
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "false_positive_rate": fp / legit if legit else 0.0,
        "scam_types": rows(SCAM_TYPE_LABELS, True),
        "legitimate_types": rows(LEGITIMATE_TYPE_LABELS, False),
        "scores": scores,
    }


def registry_hash(rules: Registry) -> str:
    """A short id for a message registry: the same rules always give the same id."""
    blob = json.dumps(registry_to_json(rules), sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


REDTEAM_BEFORE_PATH = DATA_DIR / "redteam_before.json"


def _pct(x: float) -> str:
    return f"{x:.1%}"


def _overall_row(name: str, r: Mapping[str, Any]) -> str:
    return (
        f"| {name} | {r['true_positives']} of {r['scams']} ({_pct(r['recall'])}) | {_pct(r['precision'])} | "
        f"{r['false_positives']} of {r['legitimate']} ({_pct(r['false_positive_rate'])}) |"
    )


def _type_table(before: Mapping[str, Any], after: Mapping[str, Any], scam: bool) -> str:
    key = "scam_types" if scam else "legitimate_types"
    head = "Caught" if scam else "Flagged"
    lines = [f"| Type | Messages | {head} before | {head} after |", "|---|---:|---:|---:|"]
    b = {t.type: t for t in before[key]}
    for t in after[key]:
        lines.append(f"| {t.label} | {t.messages} | {b[t.type].flagged} | {t.flagged} |")
    return "\n".join(lines)


def _held_out_verdict(design: Mapping[str, Any], held: Mapping[str, Any]) -> str:
    gap = design["recall"] - held["recall"]
    if gap >= 0.15:
        recall = (
            f"**Held-out recall is much worse than design recall:** {_pct(held['recall'])} against "
            f"{_pct(design['recall'])}. The patterns fit the wording they were designed on better than new wording."
        )
    elif gap > 0:
        recall = f"Held-out recall ({_pct(held['recall'])}) is lower than design recall ({_pct(design['recall'])}), by less than 15 points."
    else:
        recall = f"Held-out recall ({_pct(held['recall'])}) is no worse than design recall ({_pct(design['recall'])})."
    if held["false_positives"] > design["false_positives"]:
        fp = f"Held-out has more false positives: {held['false_positives']} against {design['false_positives']}."
    else:
        fp = f"False positives: {held['false_positives']} on held-out, {design['false_positives']} on design."
    return f"{recall} {fp}"


def report_data(before_rules: Registry, after_rules: Registry = MESSAGE_RULES) -> dict[str, Any]:
    """Every number in messages.md. Scores the held-out half: run once the design is final."""
    from .redteam import run_messages

    runs = {
        (split, when): evaluate_messages(rules, split=split)
        for split in ("design", "held-out")
        for when, rules in (("before", before_rules), ("after", after_rules))
    }
    after_red = run_messages(42)
    return {
        "runs": runs,
        "registry_before": registry_hash(before_rules),
        "registry_after": registry_hash(after_rules),
        "redteam_before": json.loads(REDTEAM_BEFORE_PATH.read_text(encoding="utf-8")),
        "redteam_after": {k: after_red[k] for k in ("summary", "by_category", "by_mutation", "not_counted")},
    }


def markdown(data: Mapping[str, Any]) -> str:
    runs = data["runs"]
    d_b, d_a = runs[("design", "before")], runs[("design", "after")]
    h_b, h_a = runs[("held-out", "before")], runs[("held-out", "after")]
    text = {m.id: m for m in load_messages()}
    medium = [s for s in [*d_a["scores"], *h_a["scores"]] if not s["scam"] and s["score"] >= 25]
    misses = [s for s in h_a["scores"] if s["scam"] and s["score"] < h_a["threshold"]]
    rb, ra = data["redteam_before"], data["redteam_after"]
    rb_mut = {m["name"]: m for m in rb["by_mutation"]}

    def red(m: Mapping[str, Any]) -> str:
        return f"{m['evaded']} of {m['tried']} ({_pct(m['rate'])})"

    out = [
        "# Message detector: labelled evaluation",
        "FinShield's message detector scored against a labelled set of synthetic messages, before and after adding "
        "shape-based scam patterns. Produced by `python -m app.message_eval --report`.",
        "## The message set",
        f"- {d_a['scams'] + h_a['scams']} scam messages across {len(SCAM_TYPE_LABELS)} types and "
        f"{d_a['legitimate'] + h_a['legitimate']} legitimate messages across {len(LEGITIMATE_TYPE_LABELS)} types, in "
        "`evaluation/messages/`. Every message was written for this evaluation: phone numbers are fictional "
        "(555-01xx), links are on example.com, and none is a real message.\n"
        "- Each type is split in half. The patterns were designed against the **design** half only. The "
        "**held-out** half was scored once, after the design was final.\n"
        f"- The design was frozen as message registry `{data['registry_after']}` (before the change: "
        f"`{data['registry_before']}`). Unlike the PaySim split, this freeze is a matter of process, not enforced "
        "by code. After the first held-out run, one setting was added to record the look-alike link change as data "
        "(`read_hyphenated_subdomains`), so the before registry reproduces the old detector exactly; every after "
        "score is unchanged by it, which a check confirmed message by message.\n"
        "- **One author wrote every message and every rule.** The held-out half shares that author's style, so even "
        "held-out numbers are optimistic about wording from real scammers. With 3 or 4 messages per type in each "
        "half, a single message moves a type's rate by 25 to 33 points.",
        f"## Results at the review threshold of {h_a['threshold']:g}",
        "| Set | Scams caught (recall) | Precision | Legitimate flagged (false-positive rate) |\n|---|---:|---:|---:|\n"
        + "\n".join([
            _overall_row("Design, before", d_b),
            _overall_row("Design, after", d_a),
            _overall_row("Held-out, before", h_b),
            _overall_row("Held-out, after", h_a),
        ])
        + "\n\nPrecision is shown as 0.0% when nothing was flagged.",
        "## Held-out compared with design",
        _held_out_verdict(d_a, h_a),
        "## Scam types",
        "### Held-out half\n\n" + _type_table(h_b, h_a, True),
        "### Design half\n\n" + _type_table(d_b, d_a, True),
        "## Legitimate types",
        "### Held-out half\n\n" + _type_table(h_b, h_a, False),
        "### Design half\n\n" + _type_table(d_b, d_a, False),
        (
            "Legitimate messages that scored 25 or more (medium risk, though below the review threshold): "
            + "; ".join(f"\"{text[s['id']].text}\" ({s['score']:g}, {', '.join(s['labels'])})" for s in medium)
            + "."
            if medium
            else "No legitimate message scored 25 or more."
        ),
        "## Held-out scams still missed",
        "These were left as they are: changing the patterns after seeing the held-out half would make it a second "
        "design half. Both claim a bank's fraud team; the patterns avoid that phrase because flag details quote the "
        "message, and FinShield never shows a verdict word.",
        (
            "| Type | Score | Message |\n|---|---:|---|\n"
            + "\n".join(f"| {SCAM_TYPE_LABELS[s['type']]} | {s['score']:g} | {text[s['id']].text} |" for s in misses)
            if misses
            else "None."
        ),
        "## Found after the freeze",
        "A test written after the held-out run found a false positive outside the labelled set: \"Your Microsoft 365 "
        "renewal is on Jan 3. Questions? Call us at 202-555-0101.\" scores 35 and would be flagged. The callback "
        "pattern counts \"renewal\" and \"subscription\" as alarming, and an ordinary renewal notice with a support "
        "number has both. It is kept as an expected-failure test and left unfixed here, so the held-out numbers above "
        "still measure the frozen design. A fix belongs in a separate change, checked against newly written messages.",
        "## Red team (offline mutations, seed 42)",
        "`python -m app.redteam --target messages --offline --seed 42`. Before is the detector as it stood before this "
        "change (after the respelling fix). The two runs did not try exactly the same variants: the red team's "
        "urgency-removal mutation strips whatever the detector counts as urgent language, so once threats and "
        "\"today\" were added, it stripped those too and produced different variants. Rates are comparable; counts "
        "are not identical.\n\n"
        "| | Before | After |\n|---|---:|---:|\n"
        f"| All variants evading | {red(rb['summary'])} | {red(ra['summary'])} |\n"
        + "\n".join(f"| {m['name']} | {red(rb_mut[m['name']])} | {red(m)} |" for m in ra["by_mutation"] if m["name"] in rb_mut),
        "## What changed",
        "- **Shape-based patterns** in the Known scam pattern rule: each needs who the sender claims to be (a "
        "relative on a new number, a tax office, a romantic partner, a prize, a job) **and** what they ask for "
        "(money by a payment app or wire, a callback to a number the message supplies, gift-card codes, a deposit). "
        "Neither part alone matches.\n"
        "- **Threats count as urgent language:** arrest, warrant, legal action, disconnection, closure, and \"today\".\n"
        "- **Payment apps and wire services** (Zelle, Venmo, Cash App, Western Union, MoneyGram) count a little on "
        "their own (15 points), so \"Venmo me for dinner\" stays low.\n"
        "- **Look-alike links** now read brand names in hyphenated subdomains (`usps-redelivery.example.net`).\n"
        "- Transaction rules and the review threshold are unchanged.",
    ]
    return "\n\n".join(out) + "\n"


def _summary(r: Mapping[str, Any]) -> str:
    return (
        f"{r['split']}: recall {r['true_positives']}/{r['scams']} ({r['recall']:.1%}), precision {r['precision']:.1%}, "
        f"false positives {r['false_positives']}/{r['legitimate']} ({r['false_positive_rate']:.1%})"
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.message_eval", description="Evaluate the message detector on the labelled set.")
    parser.add_argument("--split", choices=SPLITS, default="design")
    parser.add_argument("--before", action="store_true", help="score with the saved registry from before the change")
    parser.add_argument("--report", action="store_true", help="before and after on both halves; writes evaluation/messages.md")
    args = parser.parse_args(argv)
    if args.report:
        REPORT_PATH.write_text(markdown(report_data(load_before())), encoding="utf-8")
        print(f"Wrote {REPORT_PATH}")
        return 0
    rules = load_before() if args.before else MESSAGE_RULES
    r = evaluate_messages(rules, split=args.split)
    print(_summary(r))
    for t in [*r["scam_types"], *r["legitimate_types"]]:
        kind = "caught" if t.scam else "flagged"
        print(f"  {'scam' if t.scam else 'legit':5} {t.label}: {kind} {t.flagged}/{t.messages}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
