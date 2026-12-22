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
# "all" is the labelled set (both halves). "heldout_v2" is a separate set written
# before the generalization fix and scored once after it (see ``v2_report``).
SPLITS = ("design", "held-out", "heldout_v2", "heldout_v3", "all")
HELDOUT_V2_PATH = DATA_DIR / "heldout_v2.jsonl"
# Every message's score with the detector as it stood before the fix, and the
# heldout_v2 file's SHA-256 at that moment.
V2_BEFORE_PATH = DATA_DIR / "v2_before.json"
# heldout_v2's scores with the fix, taken the one time it was scored, before a
# follow-up fix made after seeing what it missed: the clean held-out result.
V2_ONCE_PATH = DATA_DIR / "v2_after_once.json"
# heldout_v3: written before the fix for verification-code theft, identity-number
# requests and advance payment for unseen items, and scored once after it.
HELDOUT_V3_PATH = DATA_DIR / "heldout_v3.jsonl"
# Every message's score (all four sets) before that fix, and heldout_v3's SHA-256.
V3_BEFORE_PATH = DATA_DIR / "v3_before.json"
# heldout_v3's scores with the fix, taken the one time it was scored.
V3_ONCE_PATH = DATA_DIR / "v3_after_once.json"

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
V2_SCAM_TYPE_LABELS = {
    "bare_domain_link": "Link written as a bare domain",
    "account_security_link": "Account-security alarm with a link",
    "prize_fee": "Prize that requires a fee",
    "emergency_secrecy": "Emergency money request with secrecy",
    "overpayment": "Buyer overpayment",
    "investment_pitch": "Investment pitch with promised returns",
    "opener_no_request": "Opener with no request (not caught on purpose)",
}
V2_LEGITIMATE_TYPE_LABELS = {
    "legit_domain_mention": "Message that mentions a website",
    "legit_security_alert": "Real security notice",
    "legit_prize": "Real prize or small fee",
    "legit_family_emergency": "Real family emergency",
    "legit_marketplace": "Real marketplace payment or refund",
    "legit_investment": "Real investment message",
    "legit_greeting": "Real introduction",
}
V3_SCAM_TYPE_LABELS = {
    "code_theft": "Request to read back a verification code",
    "identity_number_request": "Request for an identity or account number",
    "advance_payment_unseen": "Advance payment for something unseen",
}
V3_LEGITIMATE_TYPE_LABELS = {
    "legit_code_text": "Real verification-code text",
    "legit_benefits_notice": "Real benefits or HR reminder",
    "legit_rental_or_split": "Real rental application or bill split",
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


def load_heldout_v2(path: Path = HELDOUT_V2_PATH, split: str = "heldout_v2") -> list[LabelledMessage]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [LabelledMessage(r["id"], r["type"], split, r["text"], bool(r["scam"])) for r in rows]


def load_heldout_v3(path: Path = HELDOUT_V3_PATH) -> list[LabelledMessage]:
    return load_heldout_v2(path, "heldout_v3")


def load_split(split: str) -> list[LabelledMessage]:
    if split == "heldout_v2":
        return load_heldout_v2()
    if split == "heldout_v3":
        return load_heldout_v3()
    return load_messages()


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
    if messages is None:
        messages = load_split(split)
    data = [m for m in messages if split == "all" or m.split == split]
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
        "scam_types": rows({**SCAM_TYPE_LABELS, **V2_SCAM_TYPE_LABELS, **V3_SCAM_TYPE_LABELS}, True),
        "legitimate_types": rows({**LEGITIMATE_TYPE_LABELS, **V2_LEGITIMATE_TYPE_LABELS, **V3_LEGITIMATE_TYPE_LABELS}, False),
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
        "v2": v2_report(after_rules) if V2_BEFORE_PATH.exists() else None,
        "v3": v3_report(after_rules) if V3_BEFORE_PATH.exists() else None,
    }


def v2_report(after_rules: Registry = MESSAGE_RULES, before_path: Path = V2_BEFORE_PATH) -> dict[str, Any]:
    """Before and after the generalization fix on the design half, the held-out half
    and heldout_v2. "Before" is the frozen per-message scores in ``before_path``,
    taken before any change, because the fix changed detection code as well as the
    registry. Scores heldout_v2: run once, when the fix is final. Writes nothing."""
    out = _fix_report(after_rules, before_path, V2_ONCE_PATH, ("design", "held-out", "heldout_v2"),
                      HELDOUT_V2_PATH, "heldout_v2_sha256")
    out["heldout_v2_unchanged"] = out.pop("unchanged")
    return out


def v3_report(after_rules: Registry = MESSAGE_RULES, before_path: Path = V3_BEFORE_PATH) -> dict[str, Any]:
    """Before and after the fix for code theft, identity-number requests and advance
    payment for unseen items, on all four sets. "Before" is the frozen per-message
    scores in ``before_path``. Writes nothing."""
    return _fix_report(after_rules, before_path, V3_ONCE_PATH, ("design", "held-out", "heldout_v2", "heldout_v3"),
                       HELDOUT_V3_PATH, "heldout_v3_sha256")


def _fix_report(
    after_rules: Registry, before_path: Path, once_path: Path, splits: Sequence[str], held_path: Path, sha_key: str,
) -> dict[str, Any]:
    held_split = splits[-1]
    frozen = json.loads(before_path.read_text(encoding="utf-8"))
    before_scores, threshold = frozen["scores"], frozen["review_threshold"]
    once = json.loads(once_path.read_text(encoding="utf-8"))["scores"] if once_path.exists() else None
    sets = {}
    for split in splits:
        after = evaluate_messages(after_rules, split=split, threshold=threshold)
        hit_before = {row["id"]: before_scores[row["id"]] >= threshold for row in after["scores"]}
        hit_once = (
            {row["id"]: once[row["id"]] >= threshold for row in after["scores"]}
            if once is not None and split == held_split else None
        )
        types = []
        for t in after["scam_types"] + after["legitimate_types"]:
            ids = [row["id"] for row in after["scores"] if row["type"] == t.type and row["scam"] == t.scam]
            types.append({"label": t.label, "scam": t.scam, "messages": t.messages,
                          "before": sum(hit_before[i] for i in ids), "after": t.flagged,
                          "once": sum(hit_once[i] for i in ids) if hit_once else None})
        sets[split] = {
            "scams": after["scams"],
            "legitimate": after["legitimate"],
            "caught_before": sum(hit_before[r["id"]] for r in after["scores"] if r["scam"]),
            "caught_after": after["true_positives"],
            "flagged_before": sum(hit_before[r["id"]] for r in after["scores"] if not r["scam"]),
            "flagged_after": after["false_positives"],
            "caught_once": sum(hit_once[r["id"]] for r in after["scores"] if r["scam"]) if hit_once else None,
            "flagged_once": sum(hit_once[r["id"]] for r in after["scores"] if not r["scam"]) if hit_once else None,
            "types": types,
            "missed_after": [
                {"id": r["id"], "type": r["type"], "score": r["score"]}
                for r in after["scores"] if r["scam"] and r["score"] < threshold
            ],
        }
    digest = hashlib.sha256(held_path.read_bytes()).hexdigest()
    return {"sets": sets, "threshold": threshold, "unchanged": digest == frozen[sha_key]}


def v2_markdown(v2: Mapping[str, Any]) -> list[str]:
    names = {"design": "Labelled set, design half", "held-out": "Labelled set, held-out half", "heldout_v2": "heldout_v2"}
    labels = {**V2_SCAM_TYPE_LABELS, **SCAM_TYPE_LABELS}
    rows = "\n".join(
        f"| {names[k]} | {r['caught_before']}/{r['scams']} | {r['caught_after']}/{r['scams']} "
        f"| {r['flagged_before']}/{r['legitimate']} | {r['flagged_after']}/{r['legitimate']} |"
        for k, r in v2["sets"].items()
    )
    v2s = v2["sets"]["heldout_v2"]
    has_once = v2s.get("caught_once") is not None
    type_rows = "\n".join(
        f"| {t['label']} | {'Scam' if t['scam'] else 'Legitimate'} | {t['messages']} | {t['before']} | "
        + (f"{t['once']} | " if has_once else "") + f"{t['after']} |"
        for t in v2s["types"]
    )
    once_note = (
        f"**Clean held-out result: {v2s['caught_once']} of {v2s['scams']} scams caught and {v2s['flagged_once']} of "
        f"{v2s['legitimate']} legitimate flagged**, from the one time heldout_v2 was scored "
        "(`evaluation/messages/v2_after_once.json`). After seeing which scam it missed (`v2s04`, a fake order "
        "alert with a link to cancel), a follow-up fix added a pattern for purchase alerts with a link to cancel or "
        "dispute, designed on new examples in the tests. The \"after\" columns below include that follow-up, so "
        "for that tactic they are not a held-out measure."
        if has_once else ""
    )
    missed = "\n".join(f"- `{m['id']}` ({labels.get(m['type'], m['type'])}), score {m['score']:.1f}" for m in v2s["missed_after"])
    return [
        "## Generalization fix: unseen tactics (heldout_v2)",
        "An independent tester's unseen scams were mostly missed (3 of 10 caught, 0 of 18 legitimate flagged). "
        "The fix targets the tactics behind those misses, not the tester's messages, which are not in this "
        "repository. `evaluation/messages/heldout_v2.jsonl` (41 messages: at least 3 scams and 1 legitimate "
        "counterexample per tactic) was written **before** the fix, its scores with the unchanged detector were "
        "frozen in `evaluation/messages/v2_before.json` together with the file's SHA-256, and it was scored with the "
        "fixed detector once, for this report. A test fails if the file changes after the freeze"
        + ("" if v2["heldout_v2_unchanged"] else " (**it has changed: these numbers are not clean**)")
        + ". The same author wrote heldout_v2 and the fix, so even these numbers are somewhat optimistic.",
        f"Flagged means a score of at least {v2['threshold']:g}, the unchanged review threshold.\n\n"
        "| Set | Scams caught before | Scams caught after | Legitimate flagged before | Legitimate flagged after |\n"
        "|---|---:|---:|---:|---:|\n" + rows,
        *([once_note] if once_note else []),
        "### heldout_v2 by type\n\n| Type | Kind | Messages | Flagged before | "
        + ("Flagged after the fix, scored once | Flagged after the follow-up |\n|---|---|---:|---:|---:|---:|\n"
           if has_once else "Flagged after |\n|---|---|---:|---:|---:|\n")
        + type_rows,
        "### heldout_v2 scams still missed\n\n" + (missed or "None.")
        + "\n\nOpeners with no request (\"Hi, is this Kevin?\") are left uncaught on purpose: with nothing asked "
        "for, nothing tells a scam opener from a wrong number. See the README's known limits.",
        "### What changed in this fix",
        "- **Bare domains are links.** `word.word.tld` with no `https://` and no path is read as a link when it ends "
        "in a listed ending (`read_bare_domains` in the Suspicious link rule). \"e.g.\", \"Node.js\", \"3.5\", "
        "\"U.S.\" and email addresses are not.\n"
        "- **Security alarm with a link:** a blocked login, unusual sign-in or unknown device, an instruction to secure "
        "or confirm the account, and a link that is not the brand's own site.\n"
        "- **Prize with a fee:** a prize, giveaway, draw or winnings with a fee tied to claiming it (activation, "
        "release, processing, shipping, or tax before payout). It replaces the old prize shape, which counted any "
        "\"fee\" or \"tax\" next to an amount and so flagged a raffle's ticket price.\n"
        "- **Emergency with secrecy:** a relative, an emergency (accident, bail, hospital, stranded), a request to keep "
        "it secret or a lawyer who will call, and money.\n"
        "- **Overpayment:** a payment or check, more than the price, and the difference sent back or to a mover or shipper.\n"
        "- **Purchase alert with a link (follow-up):** a purchase, order or charge, an instruction to cancel or "
        "dispute it, and a link that is not the brand's own site. Real alerts that say to call the number on the card "
        "or link to the brand's own site do not match.\n"
        "- **Investment pitch:** guaranteed or per-day/per-week returns, a mentor, platform or trading group, and a "
        "small start. No longer needs cryptocurrency to be named.\n"
        "- Transaction rules and the review threshold are unchanged.",
    ]


def v3_markdown(v3: Mapping[str, Any]) -> list[str]:
    names = {"design": "Labelled set, design half", "held-out": "Labelled set, held-out half",
             "heldout_v2": "heldout_v2", "heldout_v3": "heldout_v3"}
    rows = "\n".join(
        f"| {names[k]} | {r['caught_before']}/{r['scams']} | {r['caught_after']}/{r['scams']} "
        f"| {r['flagged_before']}/{r['legitimate']} | {r['flagged_after']}/{r['legitimate']} |"
        for k, r in v3["sets"].items()
    )
    v3s = v3["sets"]["heldout_v3"]
    type_rows = "\n".join(
        f"| {t['label']} | {'Scam' if t['scam'] else 'Legitimate'} | {t['messages']} | {t['before']} | {t['after']} |"
        for t in v3s["types"]
    )
    missed = "\n".join(
        f"- `{m['id']}` ({V3_SCAM_TYPE_LABELS.get(m['type'], m['type'])}), score {m['score']:.1f}"
        for m in v3s["missed_after"]
    )
    return [
        "## Code theft, identity numbers and advance payment (heldout_v3)",
        "Three tactics: someone posing as a bank, carrier or app (or a stranger \"who sent a code by mistake\") "
        "asking the reader to read back a one-time code; a benefits program, insurer or employer asking for a "
        "Medicare number, SSN or routing and account numbers; and a deposit or fee by payment app for a pet, rental "
        "or item the reader cannot see. The fix targets the tactics, not any tester's messages, which are not in this "
        "repository. `evaluation/messages/heldout_v3.jsonl` (25 messages: at least 5 scams and 3 legitimate "
        "counterexamples per tactic) was written **before** any rule changed. Every message's score with the "
        "unchanged detector, on all four sets, was frozen in `evaluation/messages/v3_before.json` with the file's "
        "SHA-256, and heldout_v3 was scored with the fix once (`evaluation/messages/v3_after_once.json`). A test "
        "fails if the file changes after the freeze"
        + ("" if v3["unchanged"] else " (**it has changed: these numbers are not clean**)")
        + ". The same author wrote heldout_v3 and the fix, so these numbers are somewhat optimistic.",
        f"Flagged means a score of at least {v3['threshold']:g}, the unchanged review threshold.\n\n"
        "| Set | Scams caught before | Scams caught after | Legitimate flagged before | Legitimate flagged after |\n"
        "|---|---:|---:|---:|---:|\n" + rows,
        "### heldout_v3 by type\n\n| Type | Kind | Messages | Flagged before | Flagged after |\n"
        "|---|---|---:|---:|---:|\n" + type_rows,
        "### heldout_v3 scams still missed\n\n" + (missed or "None.")
        + "\n\nLeft unfixed, so heldout_v3 stays a held-out measure. Why each was missed:\n"
        "- `v3s05`: \"If you did **not** request this, text us back the code\". The negation that keeps real code "
        "texts (\"do not share this code\") low reads the earlier \"not\" in the same sentence as negating the request.\n"
        "- `v3s06`: the code is promised for later (\"you'll get a text with a code\") rather than said to be sent, "
        "and \"tell me the numbers\" does not name the code.\n"
        "- `v3s09`: \"routing and account numbers\": the identity-number pattern needs \"routing\" followed directly "
        "by \"number\".",
        "### What changed in this fix",
        "- **Code handed over:** a company, carrier, app, agent or a stranger \"who sent it by mistake\", and a request "
        "to read, reply with, share, tell or send a one-time code. Also a code the sender says they just sent with "
        "\"read it back\" or \"send it to us\". Entering a code, or \"share your referral code\", does not count, and "
        "\"never share this code\" is read as a negation, so real code texts stay low.\n"
        "- **Identity number requested:** Medicare, Medicaid, the Social Security Administration, the IRS, an insurer, "
        "HR or payroll, and a request to reply with, provide, verify or send a Medicare number, member ID, SSN, date of "
        "birth, or routing or account number. \"We will never ask for your Medicare number\" is negated.\n"
        "- **Upfront payment for something unseen:** an absent owner, keys by post, or a courier, airline or pet "
        "transport; a deposit, hold, rent or fee; and Zelle, Cash App, Venmo, \"friends and family\" or a wire. A "
        "second shape needs \"other people are interested\" in place of the absence. A payment-app request alone, such "
        "as splitting a bill, matches neither.\n"
        "- All three are data in the Known scam pattern rule's registry (patterns, negated patterns, structures). "
        "No detection code, transaction rule or review threshold changed.",
    ]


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
    if data.get("v2"):
        out += v2_markdown(data["v2"])
    if data.get("v3"):
        out += v3_markdown(data["v3"])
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
