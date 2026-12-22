"""Verification-code theft, identity-number requests and advance payment for unseen items.

Every example here was written for these tests. None comes from
``evaluation/messages/heldout_v3.jsonl``, which was written before the fix and is
scored only for the report (``python -m app.message_eval --report``).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.message_detection import assess_message
from app.message_eval import DATA_DIR
from app.message_rules import REVIEW_THRESHOLD


def _flagged(text: str) -> bool:
    return assess_message(text).risk_score >= REVIEW_THRESHOLD


def _structure(text: str) -> bool:
    return any(f.rule == "scam_structure" for f in assess_message(text).flags)


SCAMS = {
    "code theft": [
        "Verizon: to finish porting your number we sent a one-time code to your device. Please reply with that code to confirm the transfer.",
        "Hi, this is Dana from PayPal support. I've sent a security code to your phone, can you read me the code so I can lock your account?",
        "Sorry, wrong number! I had a Google Voice code sent to you by mistake. Can you text me the code?",
        "Your Cash App account will be closed. We just sent you a verification code. Send it back to us to keep your account open.",
    ],
    "identity number": [
        "Medicaid renewal: your coverage will end on the 31st. Text back your Medicaid ID number and date of birth to keep it.",
        "Social Security Administration: your benefits are suspended. Call 555-0181 and verify your SSN with an agent.",
        "Human Resources: please email your routing number and account number for direct deposit setup by end of day.",
        "Your health insurance claim is on hold. Please provide your policy number and Social Security number to release payment.",
    ],
    "advance payment": [
        "My puppies are in another state, I can ship yours by air. The $300 deposit by Zelle holds her, lots of families are asking.",
        "I'm away on a mission trip, so I can't show the house, but I'll mail the keys once you Cash App the first month's rent.",
        "The courier needs a $200 delivery insurance fee via Venmo before they can bring the sofa to you.",
        "Several people want the bike, so send a $50 deposit on Cash App to hold it for you.",
    ],
}

LEGITIMATE = {
    "code theft": [
        "123456 is your Venmo code. Never share it. Venmo will never ask you for this code.",
        "Your Uber code: 7781. Do not share this code with anyone.",
        "Use code 4410 to sign in to your Microsoft account. If you didn't request it, you can ignore this message.",
        "Share your referral code with friends and you both get $10!",
        "We sent a code to your phone. Enter it on the sign-in page. Our staff will never ask you to read it back.",
    ],
    "identity number": [
        "Your Medicare Summary Notice is ready to view in your secure account. We will never ask for your Medicare number by text.",
        "HR reminder: benefits enrollment closes Friday. Make your selections in the benefits portal.",
        "Your insurance card has been mailed. Your member ID is printed on the front.",
    ],
    "advance payment": [
        "Thanks for viewing the flat! Applications go through our online portal, and nothing is due until the lease is signed.",
        "Rent split for December: your part is $640. Zelle me by the 1st.",
        "I'll hold the bike for you until Saturday, pay when you pick it up. Cash or Venmo is fine.",
    ],
}


@pytest.mark.parametrize("tactic, text", [(t, x) for t, xs in SCAMS.items() for x in xs])
def test_tactic_is_caught(tactic, text):
    assert _structure(text) and _flagged(text), assess_message(text)


@pytest.mark.parametrize("tactic, text", [(t, x) for t, xs in LEGITIMATE.items() for x in xs])
def test_legitimate_counterexample_is_not_flagged(tactic, text):
    assert not _flagged(text), assess_message(text)


def test_a_payment_app_request_alone_is_not_a_scam_shape():
    # The request needs corroboration from who is asking or what is being held.
    assert not _structure("Can you Zelle me the $200 deposit? Thanks!")


def test_heldout_v3_is_unchanged_since_it_was_frozen():
    frozen = json.loads((DATA_DIR / "v3_before.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((DATA_DIR / "heldout_v3.jsonl").read_bytes()).hexdigest()
    assert digest == frozen["heldout_v3_sha256"]
