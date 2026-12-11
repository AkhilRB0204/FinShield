"""Scam-message patterns the message engine must catch, and the ordinary messages
that resemble them and must stay low.

Each category has scam examples, which must reach the review threshold through
the named indicator, and legitimate counterexamples, which must stay low risk.
"""

from __future__ import annotations

import json
import re

import pytest

from app.message_detection import assess_message, parse_message
from app.message_rules import MESSAGE_RULES, REVIEW_THRESHOLD
from app.models import RiskLevel

ZW = "​"  # zero-width space
ZWJ = "‍"  # zero-width joiner, as used inside emoji sequences


def _labels(text: str) -> list[str]:
    return [MESSAGE_RULES[flag.rule].label for flag in assess_message(text).flags]


def _detail(text: str, rule: str) -> str:
    return next(flag.detail for flag in assess_message(text).flags if flag.rule == rule)


# --- Examples ----------------------------------------------------------------------

SCAMS = {
    "toll_unpaid_with_lookalike_link": (
        "Known scam pattern",
        "E-ZPass: You have an unpaid toll of $4.15. Pay now to avoid a $50 late fee: https://ezpass-tollpay.com/pay",
    ),
    "toll_outstanding_balance": (
        "Known scam pattern",
        "Outstanding toll balance on your account. Settle today at https://e-zpass-portal.info to avoid suspension.",
    ),
    "toll_link_without_payment_words": (
        "Known scam pattern",
        "You have an unpaid toll on your account. Details: https://toll-services-ny.com/inv",
    ),
    "delivery_redelivery_fee": (
        "Known scam pattern",
        "USPS: Your package could not be delivered due to an incomplete address. "
        "A $1.99 redelivery fee applies: https://usps-redelivery.top/track",
    ),
    "delivery_shortened_link": (
        "Known scam pattern",
        "Your parcel could not be delivered. Pay the redelivery fee here: https://bit.ly/3xYzAb",
    ),
    "crypto_fine_at_atm": (
        "Cryptocurrency request",
        "Your account is under investigation. To avoid arrest, pay the fine in Bitcoin at the nearest "
        "crypto ATM within 24 hours.",
    ),
    "crypto_btc_wallet_and_doubling": (
        "Cryptocurrency request",
        "Send 0.05 BTC to bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh and we will double your crypto "
        "within the hour. Guaranteed returns!",
    ),
    "crypto_eth_wallet_verification": (
        "Cryptocurrency request",
        "To verify your wallet, deposit 200 USDT to 0x52908400098527886E0F7030069857D2E4169EE7",
    ),
    "crypto_legacy_btc_address": (
        "Cryptocurrency request",
        "Your refund is ready. Send the processing fee to 1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2 to release it.",
    ),
    "bec_changed_account_email_only": (
        "Known scam pattern",
        "Hi, please note we've changed our bank account. Kindly wire to the new account today. "
        "I'm traveling, so email only please.",
    ),
    "bec_updated_details_dont_call": (
        "Known scam pattern",
        "From: Accounts <accounts@acme-supplies.co>\nSubject: Updated banking details\n\n"
        "Please use our updated banking details below for all future payments. This is urgent. "
        "Don't call the office, our phones are down.",
    ),
    "bec_new_account_for_payment": (
        "Known scam pattern",
        "Going forward please use our new account for payments. We need this processed as soon as possible.",
    ),
    "zero_width_split_brand_and_request": (
        "Disguised text",
        f"Your Pay{ZW}Pal account is limited. Ver{ZW}ify your account at https://paypal-help.net",
    ),
    "zero_width_split_gift_cards": (
        "Disguised text",
        f"Urgent: buy two Apple gi{ZW}ft ca{ZW}rds and send me the codes, I'm in a meeting.",
    ),
    "cyrillic_lookalike_domain_and_text": (
        "Disguised text",
        "Your аccount at PаyPal has been limited. Sign in to https://pаypal.com/restore",
    ),
    "cyrillic_lookalike_sender_name": (
        "Disguised text",
        "From: Сhase Security <alerts@gmail.com>\n\nUnusual activity detected. Log in to restore access.",
    ),
}

LEGITIMATE = {
    "toll_statement_no_link_or_payment": (
        "Your E-ZPass statement for November is ready. Toll balance: $23.40. Your account will be "
        "replenished automatically from the card on file; nothing else is needed."
    ),
    "toll_balance_autopaid": "E-ZPass: your toll balance is $12.40. Nothing to do; it is paid automatically.",
    "delivery_notice_on_official_site": (
        "USPS: Your package could not be delivered because no one was home. "
        "Schedule a redelivery at https://tools.usps.com/redelivery"
    ),
    "friend_on_bitcoin_prices": (
        "Did you see Bitcoin hit $97k today? Wish I'd bought more crypto in 2020 😅 Want to grab lunch Friday?"
    ),
    "friend_weighing_bitcoin": "lol should I pay off my car or buy bitcoin? also send me that article",
    "savings_advert_guaranteed_return": (
        "Lock in a 12-month CD with a guaranteed return of 4.5% APY. Visit any branch to open one."
    ),
    "vendor_bank_details_unchanged": (
        "Hi Sam, just confirming our bank details are unchanged. Please pay invoice 4471 as usual. Thanks!"
    ),
    "vendor_warning_about_new_details": (
        "Reminder: our bank details are unchanged. If you ever receive an email claiming we have "
        "new bank details, please call us to confirm."
    ),
    "new_payroll_account_mentioned": (
        "We opened a new bank account for payroll; nothing changes for you. See you at the 3pm call today."
    ),
    "emoji_with_joiners": f"Happy birthday!! 🎉👨{ZWJ}👩{ZWJ}👧 Can't wait to see you all on Saturday ❤️️",
    "russian_text": "Привет! Как дела? Увидимся в субботу.",
}

# Everyday messages written to stress the disguise-tolerant matching: digits inside
# words, hyphens and dots, doubled letters, and two real words that read as one
# keyword when joined ("in voice"). Written before the matching was changed.
EVERYDAY = {
    "two_factor_and_times": "Your 2FA is on. Next time you sign in on a new device we'll text a code to your phone.",
    "meeting_room_numbers": "Meeting moved to 3pm in room 4B. Bring the Q3 numbers and the 2024 plan.",
    "in_voice_mode": "Can you send me the memo? I'll listen to it in voice mode on the drive.",
    "release_notes": "The b2b team shipped v1.3 today; release notes are in the wiki.",
    "excited_weekend": "Sooo excited for the weekend!!! Let's gooo 🎉",
    "order_on_hold_restock": "Your order #A1B2 is on hold while we restock. We'll email you when it ships.",
    "running_late": "I'll be 5 min late, parking now.",
    "four_by_four": "The 4x4 needs new tyres; the garage says 3-4 days.",
    "re_sign_lease": "Re-sign the lease by Friday and drop it at the office.",
    "bank_holiday_payroll": "Bank holiday Monday, the office is closed. Payroll goes out Friday as usual.",
    "statement_ready": "Your account statement for March is ready to view in the app.",
    "loan_paid_off": "Car loan paid off!!! 🥳 Finallyyy",
    "birthday_card_and_cake": "Grandma's 80th: bring a card for the guestbook and $10 for the cake fund.",
    "parcel_held_at_counter": "Your parcel is on hold at the post office counter; bring ID to collect it.",
    "router_password_sticker": "The router password is on the sticker under the box.",
    "forms_for_hospital": "I'll bring the folder with mom's SSN card for the hospital forms tomorrow.",
    "football_score": "3-1 at halftime, the k1ds are going wild",
    "pin_the_post": "Can someone pin the post about Saturday's cleanup? Thanks!",
    "pay_back_lunch": "I'll pay you back for lunch tomorrow, thanks for covering!",
    "co_op_shift": "Co-op shift swap: I'll take Tuesday if you take Thursday.",
}


@pytest.mark.parametrize("label, text", SCAMS.values(), ids=SCAMS.keys())
def test_scam_is_flagged_by_its_indicator(label, text):
    assessment = assess_message(text)
    assert label in _labels(text), [(f.rule, f.detail) for f in assessment.flags]
    assert assessment.risk_score >= REVIEW_THRESHOLD, (assessment.risk_score, _labels(text))


@pytest.mark.parametrize("text", [*LEGITIMATE.values(), *EVERYDAY.values()], ids=[*LEGITIMATE, *EVERYDAY])
def test_legitimate_message_stays_low(text):
    assessment = assess_message(text)
    assert assessment.risk_level == RiskLevel.LOW, [(f.rule, f.points, f.detail) for f in assessment.flags]


# --- Respelled keywords ------------------------------------------------------------

RESPELLED = {
    "digits_for_letters": (
        "Gift cards",
        "Hi, it's your manager. I need 5 g1ft c4rds for a client today. Send me the c4rd c0des.",
    ),
    "split_keyword": (
        "payment or bank details",
        "Please confirm the rou-ting number and acc.ount number so we can process your refund.",
    ),
    "doubled_letters": (
        "payment or bank details",
        "Your baanking details need updating. Reply with your bank detailss today.",
    ),
    "split_with_space": (
        "login credentials",
        "IT desk: reply with your pass word so we can move your mailbox.",
    ),
}


@pytest.mark.parametrize("expected, text", RESPELLED.values(), ids=RESPELLED.keys())
def test_respelled_keywords_still_match_and_are_quoted_as_written(expected, text):
    flag = next(f for f in assess_message(text).flags if f.rule == "sensitive_request")
    assert expected.lower() in flag.detail.lower()
    # The detail quotes the message's own spelling, not a cleaned-up one.
    quoted = re.findall(r'"([^"]+)"', flag.detail)
    assert quoted and all(q in text for q in quoted), (quoted, text)


def test_a_respelled_request_scores_the_same_as_the_plain_one():
    plain = "URGENT: buy 4 gift cards immediately and send me the card codes. Don't call, I'm in a meeting."
    respelled = "URGENT: buy 4 g1ft c4rds immediately and send me the card c0des. Don't call, I'm in a meeting."
    assert assess_message(plain).risk_score >= REVIEW_THRESHOLD
    assert assess_message(respelled).risk_score == assess_message(plain).risk_score


def test_numbers_are_not_read_as_letters():
    from app.message_detection import _undo_digit_letters

    assert _undo_digit_letters("Invoice 4471 for $97, due 3/15") == "Invoice 4471 for $97, due 3/15"
    assert _undo_digit_letters("g1ft c4rd p@ss") == "gift card pass"
    # Same length, so a match on the readable copy quotes the same stretch of the original.
    text = "Send the c4rd c0des n0w"
    assert len(_undo_digit_letters(text)) == len(text)


@pytest.mark.parametrize("text", [t for _, t in SCAMS.values()] + list(LEGITIMATE.values()))
def test_details_are_readable_and_render_no_verdict(text):
    for flag in assess_message(text).flags:
        assert not re.search(r"\b[a-z]+_[a-z_]+\b", flag.detail), flag.detail
        assert "fraud" not in flag.detail.lower(), flag.detail


# --- Specific behaviour ------------------------------------------------------------


def test_gift_card_is_still_a_gift_card_request():
    text = "I need you to buy three Google Play gift cards for a client and send me the card codes."
    detail = _detail(text, "sensitive_request")
    assert detail.startswith("The message mentions gift cards (")
    assert next(f for f in assess_message(text).flags if f.rule == "sensitive_request").severity == 1.0


def test_gift_card_split_by_zero_width_characters_is_still_a_gift_card_request():
    text = f"Please buy a gi{ZW}ft c{ZW}ard and send me the code."
    assert _detail(text, "sensitive_request").startswith('The message mentions gift cards ("gift card")')
    assert '"gift"' in _detail(text, "disguised_text")


def test_toll_scam_quotes_the_link_when_it_stands_in_for_a_payment_request():
    detail = _detail(SCAMS["toll_link_without_payment_words"][1], "scam_structure")
    assert 'a link to "toll-services-ny.com"' in detail


def test_a_mention_of_bitcoin_is_not_a_payment_request():
    for text in (LEGITIMATE["friend_on_bitcoin_prices"], LEGITIMATE["friend_weighing_bitcoin"]):
        assert "Sensitive request" not in _labels(text)
        assert "Cryptocurrency request" not in _labels(text)


def test_wallet_addresses_are_recognized_and_shortened():
    detail = _detail(SCAMS["crypto_eth_wallet_verification"][1], "crypto_request")
    assert 'an Ethereum wallet address ("0x529084…169EE7")' in detail
    detail = _detail(SCAMS["crypto_btc_wallet_and_doubling"][1], "crypto_request")
    assert "a Bitcoin wallet address" in detail


def test_zero_width_characters_are_removed_before_matching():
    message = parse_message(f"Ver{ZW}ify your pass⁠word﻿ now")
    assert message.body == "Verify your password now"
    assert message.zero_width_words == ("Verify", "password")


def test_emoji_joiners_are_not_disguised_text():
    assert "Disguised text" not in _labels(LEGITIMATE["emoji_with_joiners"])


def test_lookalike_letters_are_read_as_latin_only_in_mixed_words():
    message = parse_message("PаyPal: Привет")
    assert message.body == "PayPal: Привет"
    assert message.mixed_alphabet_words == ("PayPal",)


def test_lookalike_domain_is_not_mistaken_for_the_brand_itself():
    detail = _detail(SCAMS["cyrillic_lookalike_domain_and_text"][1], "suspicious_link")
    assert 'imitates the name "paypal"' in detail
    assert "look-alike letters from another alphabet" in detail


def test_punycode_domain_is_decoded_and_compared():
    detail = _detail("Restore access: https://xn--pypal-4ve.com/login", "suspicious_link")
    assert 'imitates the name "paypal"' in detail


def test_hyphenated_brand_domain_imitates_the_brand():
    assert 'imitates the name "ezpass"' in _detail(SCAMS["toll_outstanding_balance"][1], "suspicious_link")


def test_registry_is_plain_serializable_data():
    for cfg in MESSAGE_RULES.values():
        json.dumps({"weight": cfg.weight, "label": cfg.label, "params": cfg.params})
