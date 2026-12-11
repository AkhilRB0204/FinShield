"""Shape-based scam patterns: who the sender claims to be plus what they ask for.

The labelled set in ``evaluation/messages/`` is synthetic (fictional numbers,
example.com links). Its held-out half was scored once before these tests were
written; see ``evaluation/messages.md``.
"""

from __future__ import annotations

import re

import pytest

from app.evaluate import evaluate as evaluate_generated
from app.message_detection import assess_message
from app.message_eval import evaluate_messages, load_before, load_messages, registry_from_json, registry_to_json
from app.message_rules import MESSAGE_RULES, REVIEW_THRESHOLD
from app.models import RiskLevel

TEXT = {m.id: m.text for m in load_messages()}

# The nine messages reported as missed, as written in the labelled set.
REPORTED = {
    "new_number_bill": "s01",
    "safe_account_by_zelle": "s15",
    "task_job_deposit": "s29",
    "accidental_venmo": "s22",
    "romance_customs_fee": "s36",
    "tech_support_number": "s43",
    "irs_arrest_gift_cards": "s50",
    "usps_redelivery_link": "s14",
    "amazon_refund_link": "s23",
}

# Held-out scams the design still misses. Listed so a change shows up. s12 ("If this
# wasn't you, call our fraud team at (800) 555-0129") has been caught since the red-team
# fixes added "if this wasn't you" to the callback pattern; it was a known miss when
# that fix was designed, so it is not independent evidence for it.
KNOWN_HELD_OUT_MISSES = {"s08"}


@pytest.mark.parametrize("message_id", REPORTED.values(), ids=REPORTED.keys())
def test_reported_scams_reach_review(message_id):
    assessment = assess_message(TEXT[message_id])
    assert assessment.risk_score >= REVIEW_THRESHOLD, [(f.rule, f.points) for f in assessment.flags]


# Legitimate messages of the kinds that must stay low, written for these tests
# (they are not in the labelled set).
EVERYDAY_LOW = {
    "verification_code": "Your Coinbase verification code is 771204. Never share this code with anyone, including Coinbase staff.",
    "verification_code_bank": "Wells Fargo: 403921 is your code. We'll never ask for it. Don't share this code.",
    "bank_alert_back_of_card": (
        "Chase Fraud Alert: did you make a $482.17 purchase at TARGET with card ending 7710? Reply YES or NO. "
        "If you don't recognize it, call the number on the back of your card."
    ),
    "bank_alert_new_device": "Citi: a new device signed in to your account. Not you? Call the number on the back of your card.",
    "delivery_confirmation": "FedEx: Your package was delivered at 11:02 AM and left at the front door.",
    "appointment_reminder": "Reminder: your eye exam is Tue Dec 16 at 2:30 PM with Dr. Kim. Reply C to confirm or call 202-555-0168 to change it.",
    "payroll_deposit": "Payday! Your direct deposit of $2,315.40 from Harbor Foods has posted to checking ending 4410.",
    "friend_payback_venmo": "Brunch was $68, so $34 each. Venmo me @jess-m when you can, no rush!",
    "friend_payback_zelle": "Can you Zelle me $20 for the concert parking? Thanks!",
    "work_urgency": "URGENT: legal needs the signed contract today before 5 pm. Can you send it right away?",
    "work_urgency_call": "Client call moved up to 2 pm today, please join immediately when you see this.",
}


@pytest.mark.parametrize("text", EVERYDAY_LOW.values(), ids=EVERYDAY_LOW.keys())
def test_everyday_messages_stay_low(text):
    assessment = assess_message(text)
    assert assessment.risk_level == RiskLevel.LOW, [(f.rule, f.points, f.detail) for f in assessment.flags]


def test_the_labelled_set_matches_the_report():
    result = evaluate_messages(split="all")
    flagged_legit = [s["id"] for s in result["scores"] if not s["scam"] and s["score"] >= REVIEW_THRESHOLD]
    missed = {s["id"] for s in result["scores"] if s["scam"] and s["score"] < REVIEW_THRESHOLD}
    assert flagged_legit == []
    assert missed == KNOWN_HELD_OUT_MISSES


def test_a_claim_or_a_request_alone_does_not_match():
    for text in (
        "Hi Mum, it's Sam, new number. See you Sunday!",  # claim, no request
        "Can you send me $40 for the tickets?",  # request, no claim
    ):
        labels = [f.rule for f in assess_message(text).flags]
        assert "scam_structure" not in labels, text


@pytest.mark.xfail(
    strict=True,
    reason="Found after the design freeze: the callback pattern counts 'renewal' as alarming, so an ordinary "
    "renewal notice with a support number is flagged. Left unfixed so the held-out numbers stay clean.",
)
def test_an_ordinary_renewal_notice_with_a_support_number_stays_low():
    text = "Your Microsoft 365 renewal is on Jan 3. Questions? Call us at 202-555-0101."
    assert assess_message(text).risk_score < REVIEW_THRESHOLD


def test_a_callback_needs_a_number_the_message_supplies():
    alarm = "Security alert: your account was hacked. Call {} now to secure it."
    supplied = assess_message(alarm.format("202-555-0123"))
    back_of_card = assess_message(alarm.format("the number on the back of your card"))
    assert supplied.risk_score >= REVIEW_THRESHOLD
    assert "scam_structure" not in [f.rule for f in back_of_card.flags]
    detail = next(f.detail for f in supplied.flags if f.rule == "scam_structure")
    assert '"202-555-0123"' in detail


def test_pattern_details_are_readable_and_render_no_verdict():
    for m in load_messages():
        for f in assess_message(m.text).flags:
            if f.rule == "scam_structure":
                assert not re.search(r"\b[a-z]+_[a-z_]+\b", f.detail), f.detail
                assert "fraud" not in f.detail.lower(), f.detail


def test_the_saved_before_registry_round_trips_and_lacks_the_new_patterns():
    before = load_before()
    assert registry_from_json(registry_to_json(MESSAGE_RULES)) == MESSAGE_RULES
    assert len(before["scam_structure"].params["structures"]) < len(MESSAGE_RULES["scam_structure"].params["structures"])
    assert "read_hyphenated_subdomains" not in before["suspicious_link"].params
    # Old link reading: a brand inside a hyphenated subdomain went unnoticed.
    link = "Track it at https://usps-redelivery-help.example.com/track"
    assert "suspicious_link" not in [f.rule for f in assess_message(link, before).flags]
    assert "suspicious_link" in [f.rule for f in assess_message(link).flags]


def test_generated_transaction_evaluation_is_unchanged():
    metrics = evaluate_generated()
    assert (metrics.episodes_caught, metrics.episodes, metrics.false_positives) == (40, 40, 1)
