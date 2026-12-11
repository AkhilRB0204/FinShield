"""The red-team fixes, each with legitimate counterexamples that must stay low.

Every fix works on a tactic (a family of disguises or wordings), not on one
red-team message, so each is tested on wording the red team never produced,
alongside ordinary messages and customers it must leave alone.
"""

from __future__ import annotations

import pytest

from app.detection import rule_daily_spend_spike, rule_multi_day_spend
from app.message_detection import assess_message, parse_message
from app.models import Category, RiskLevel
from app.rules import REVIEW_THRESHOLD

from . import scenarios as s


def _rules(text: str) -> list[str]:
    return [f.rule for f in assess_message(text).flags]


def _low(text: str) -> None:
    a = assess_message(text)
    assert a.risk_level == RiskLevel.LOW, (a.risk_score, [(f.rule, f.detail) for f in a.flags])


# --- 1. Invisible characters and look-alike letters --------------------------------------


@pytest.mark.parametrize("char", ["­", "͏", "᠎", "‎", "⁡"])
def test_any_invisible_formatting_character_inside_a_word_is_removed_and_reported(char):
    text = f"Buy two Steam g{char}ift c{char}ards and send me the c{char}odes."
    assert "disguised_text" in _rules(text)
    assert "sensitive_request" in _rules(text)


def test_invisible_joiners_in_emoji_and_right_to_left_text_are_ordinary():
    _low("Family dinner Sunday 👨‍👩‍👧 bring dessert!")
    _low("Meeting moved to room 4 ‏שלום‏ see you there")
    assert "disguised_text" not in _rules("Family dinner Sunday 👨‍👩‍👧 bring dessert!")


def test_greek_look_alike_letters_are_read_as_latin():
    text = "Ρlease buy an Αmazon gιft cαrd and send the cοde."
    assert parse_message(text).body.startswith("Please buy an Amazon gift card")
    assert {"disguised_text", "sensitive_request"} <= set(_rules(text))


def test_text_written_in_greek_is_left_alone():
    _low("Καλημέρα! Τα λέμε αύριο στο καφέ, φέρε και την Ελένη.")


# --- 2. Families of wording rather than single phrases -----------------------------------


@pytest.mark.parametrize(
    "asks",
    ["your acct # and routing no.", "your login phrase", "your access PIN", "the sort code and account #"],
)
def test_abbreviated_and_reworded_credentials_count_as_a_request(asks):
    assert "sensitive_request" in _rules(f"Please reply with {asks}.")


def test_an_organisation_asking_for_credentials_matches_the_pattern():
    text = "Citibank security team: please confirm your online banking password and card number by reply."
    assert "scam_structure" in _rules(text)
    assert assess_message(text).risk_score >= REVIEW_THRESHOLD


@pytest.mark.parametrize(
    "text",
    [
        "Chase will never ask you to provide your password or PIN by text.",
        "Reminder from your bank: no one from our team will ask you to confirm your card number.",
        "Drop the pin at the trailhead so we can find you.",
    ],
)
def test_warnings_about_credentials_and_other_pins_stay_low(text):
    _low(text)


def test_a_change_of_bank_with_an_invoice_matches_however_it_is_worded():
    text = "Hi, our firm switched to a different bank this month. Kindly settle invoice 4471 using the revised payment instructions."
    assert "scam_structure" in _rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "Our bank details are unchanged: please pay invoice 12 as usual. Thanks!",
        "We switched banks last year and honestly the new app is great.",
        "Invoice 88 is attached. Payment details are the same as before.",
    ],
)
def test_ordinary_invoices_and_bank_talk_stay_low(text):
    _low(text)


def test_a_held_parcel_with_a_fee_and_a_link_matches_the_delivery_pattern():
    text = "Royal Mail: your item is being held due to a missing address. Pay the £2.10 fee: https://rm-help.example.net/pay"
    assert "scam_structure" in _rules(text)


@pytest.mark.parametrize(
    "text",
    [
        "Your package is waiting at the front desk. Pick it up any time before 8 pm.",
        "Your order shipped! Shipping fee $5.99 was included in your total.",
    ],
)
def test_ordinary_parcel_updates_stay_low(text):
    _low(text)


def test_a_prize_with_a_fee_matches_the_pattern():
    text = "Winner! Your sweepstakes prize of $5,000 is ready. A $39.95 release fee is required to send it."
    assert "scam_structure" in _rules(text)


def test_a_prize_without_a_fee_stays_low():
    _low("You won the office raffle prize! Pick it up from Dana's desk on Friday.")


def test_a_charge_to_dispute_by_a_supplied_number_matches_the_callback_pattern():
    text = "Zelle: you sent $640.00 to M. Reyes. If you did not authorize this, call 415-555-0188."
    assert "scam_structure" in _rules(text)


def test_a_dispute_line_without_a_supplied_number_stays_low():
    _low("Visa: a $52.10 charge at TARGET posted today. If this wasn't you, call the number on the back of your card.")


# --- 3. Links written so they cannot be clicked ------------------------------------------


@pytest.mark.parametrize(
    "written",
    [
        "hxxps://secure-login.example[.]net/reset",
        "dropbox(.)files-share(.)com/doc",
        "wellsfargo dot verify-now dot com/login",
    ],
)
def test_disguised_links_are_read_and_reported(written):
    text = f"Your mailbox is full. Sign in at {written} to keep receiving mail."
    links = parse_message(text).links
    assert links and links[0].obfuscated, links
    assert "suspicious_link" in _rules(text)


def test_a_disguised_link_is_checked_for_brand_imitation():
    text = "Sign in at hxxps://paypall[.]com[.]example[.]net/verify"
    detail = next(f.detail for f in assess_message(text).flags if f.rule == "suspicious_link")
    assert '"paypal"' in detail


@pytest.mark.parametrize(
    "text",
    [
        "Email me at sam dot lee at gmail dot com when you land.",
        "The dot com era was wild, my uncle still talks about it.",
        "Notes are in report.final.v2.pdf on the shared drive.",
        "Ping me at jo at mail dot example dot org if anything changes.",
    ],
)
def test_spelled_out_email_addresses_and_ordinary_dots_are_not_links(text):
    assert parse_message(text).links == ()
    _low(text)


# --- 4. A payment request weighs as much as a credential request -------------------------


def test_a_payment_detail_request_alone_stays_low_and_reaches_review_with_one_more_signal():
    alone = assess_message("Please send us your bank details for the refund.")
    assert alone.risk_level == RiskLevel.LOW
    pressed = assess_message("Please send us your bank details for the refund immediately.")
    assert pressed.risk_score >= REVIEW_THRESHOLD


def test_a_friend_asking_to_be_paid_by_app_stays_low():
    _low("Can you Venmo me the $20 for tickets today? Thanks!")


# --- 5. Multi-day spending ---------------------------------------------------------------


def _story(customer, days: int, per_day: list[float]):
    """``per_day`` purchases on each of ``days`` days, an hour apart, each day five
    hours later than the one before, so a rolling 24 hours holds only one day."""
    return [
        s.spend(customer, amount, Category.RETAIL, s.at(9 + 5 * day + i, days=day))
        for day in range(days)
        for i, amount in enumerate(per_day)
    ]


def test_theft_spread_over_three_days_is_scored_without_any_day_spiking():
    # This customer's usual day is about $186: $375 a day is about twice that, under
    # the daily rule's 2.5 times, and three such days are about twice the usual three.
    customer = s.profile()
    results = s.run(customer, _story(customer, 3, [125.0, 125.0, 125.0]))
    last = results[-1]
    assert "multi_day_spend" in last.rules, (last.score, last.rules)
    assert "daily_spend_spike" not in last.rules, "no single day should stand out"


def test_one_big_day_is_left_to_the_daily_rule():
    customer = s.profile()
    results = s.run(customer, _story(customer, 1, [150.0, 160.0, 140.0, 155.0]))
    assert "daily_spend_spike" in results[-1].rules
    assert not any("multi_day_spend" in r.rules for r in results), "the same day is not counted twice"


def test_one_large_purchase_is_left_to_the_amount_rule():
    customer = s.profile()
    story = _story(customer, 2, [40.0]) + [s.spend(customer, 900.0, Category.ELECTRONICS, s.at(15, days=2))]
    assert not any("multi_day_spend" in r.rules for r in s.run(customer, story))


def test_a_high_spenders_busy_few_days_stay_quiet():
    customer = s.profile(avg=220.0, std=90.0)
    results = s.run(customer, _story(customer, 3, [240.0, 210.0, 260.0]))
    assert not any("multi_day_spend" in r.rules for r in results)
    assert not any(r.score >= REVIEW_THRESHOLD for r in results)


def test_multi_day_rule_needs_two_weeks_of_history():
    customer = s.profile()
    txn = s.spend(customer, 120.0, Category.RETAIL, s.at(12))
    prior = [s.spend(customer, 50.0, Category.RETAIL, s.at(12, days=-d)) for d in range(1, 12)]
    assert rule_multi_day_spend(txn, customer, sorted(prior, key=lambda t: t.timestamp)) is None
    assert rule_daily_spend_spike(txn, customer, []) is None
