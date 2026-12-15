"""The message detector's generalization fix: tactics, not specific messages.

Every example here was written for these tests. None comes from
``evaluation/messages/heldout_v2.jsonl``, which was written before the fix and
is scored only for the report (``python -m app.message_eval --report``).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.message_detection import assess_message, parse_message
from app.message_eval import DATA_DIR
from app.message_rules import REVIEW_THRESHOLD


def _flagged(text: str) -> bool:
    return assess_message(text).risk_score >= REVIEW_THRESHOLD


def _structure(text: str) -> bool:
    return any(f.rule == "scam_structure" for f in assess_message(text).flags)


# --- 1. Bare domains are links ------------------------------------------------------------


@pytest.mark.parametrize("text, host", [
    ("Pay the fee at netflix-billing-help.example.com today", "netflix-billing-help.example.com"),
    ("Visit secure-login.example.org.", "secure-login.example.org"),
    ("Go to usps-redelivery.example.net, then confirm.", "usps-redelivery.example.net"),
    ("details: my-bank.example.co", "my-bank.example.co"),
])
def test_bare_domains_are_read_as_links(text, host):
    assert [link.host for link in parse_message(text).links] == [host]
    assert not parse_message(text).links[0].obfuscated


@pytest.mark.parametrize("text", [
    "See e.g. the attached notes.",
    "That is, i.e. the second one.",
    "Built with Node.js and Vue.js.",
    "The store is 3.5 miles away.",
    "Open to U.S. residents only.",
    "Upgrade to v2.0 next week.",
    "Write to sam@mail.example.com or john.smith@example.org for help.",
    "It ended.Then we left.",
])
def test_ordinary_text_is_not_a_link(text):
    assert parse_message(text).links == ()


@pytest.mark.parametrize("text", [
    "Restore access: https://xn--pypal-4ve.com/login",
    "Open https://my-bank.example.com/a-b.example.net now",
    "Visit www.secure-site.example.com/help",
])
def test_an_address_inside_a_full_url_is_not_a_second_link(text):
    assert len(parse_message(text).links) == 1


def test_a_bare_lookalike_domain_scores_like_the_same_link_with_https():
    bare = "Your PayPal account is limited. Review it at paypal-account-review.example.net to restore access."
    full = bare.replace("paypal-account-review.example.net", "https://paypal-account-review.example.net/review")
    assert assess_message(bare).risk_score == assess_message(full).risk_score >= REVIEW_THRESHOLD


def test_a_bare_domain_alone_is_not_flagged():
    assert not _flagged("Our new opening hours are posted on joescafe.example.com. See you soon!")


# --- 2-6. Tactics ----------------------------------------------------------------------------

SCAMS = {
    "security alarm with a link": [
        "Alert: a sign-in attempt from an unknown device was blocked. Secure your account here: verify-login.example.com",
        "Someone tried to log in to your email from Romania. If this wasn't you, protect your account at https://mail-guard.example.net",
        "Unusual login detected on your streaming account. Confirm it's you or your account will be locked: https://stream-help.example.org/x",
    ],
    "prize with a fee": [
        "You have been selected to receive a $1,000 store voucher in our anniversary giveaway! A small release fee of $14 applies.",
        "Your jackpot winnings are waiting. Pay the taxes before payout and the funds will be released to you.",
        "Our grand draw picked you! Just cover the shipping and handling so we can send your new laptop.",
    ],
    "emergency with secrecy": [
        "Nana it's me, I got arrested after a fender bender and need $1,800 for bail. Please don't tell Mum, my lawyer will call you.",
        "Uncle, I'm stranded at the airport, my bag was stolen. Can you Zelle me $400? Keep this between us please.",
        "Grandpa, I'm in the hospital after an accident and need money for the deposit. Don't tell Dad, he'll be furious. Send $700 by Venmo.",
    ],
    "overpayment": [
        "I've sent you a cashier's check for $950 for the $400 table, the extra covers my mover. Please pay the mover the difference.",
        "My payment of $600 went through but that's more than the price, sorry! Could you send the balance back by Cash App?",
        "I mailed a money order for too much by mistake. Please wire the excess to my shipping agent who will collect the item.",
    ],
    "purchase alert with a link": [
        "Best Buy: a purchase of a MacBook Air ($1,099.99) was made with your account. If you didn't make this purchase, cancel it here: bestbuy-orders-help.example.net",
        "Your Norton subscription has renewed and you were charged $399.00. To cancel the charge visit https://norton-billing-desk.example.org/refund",
        "eBay: an order for a PlayStation 5 was placed using your card. If you did not authorize this, dispute it at ebay-resolution.example.com",
    ],
    "investment pitch": [
        "My mentor's trading platform pays 3% daily, guaranteed. You can start with $150 and I'll show you how.",
        "Join our VIP group: guaranteed profits from forex trading, zero risk, minimum deposit $100.",
        "I earn 20% weekly with this AI trading bot. You only need $250 to start investing.",
    ],
}

LEGITIMATE = {
    "security alarm with a link": [
        "We noticed a new sign-in to your account. If this was you, there's nothing to do. Otherwise, open the app.",
        "You asked to reset your password. Use this link to choose a new one: https://accounts.example.com/reset",
    ],
    "prize with a fee": [
        "Congratulations, you won the bake-off! Your prize ribbon is at the community centre desk.",
        "Raffle tickets are $5 each and the winner gets a hamper. The entry fee goes to the school.",
    ],
    "emergency with secrecy": [
        "Mom, Sam fell at practice and we're at the hospital getting it checked. He's fine. Don't tell Grandma yet, she'll worry.",
        "Dad, my car got towed and the impound fee is $180. I'll sort it out myself tomorrow, just letting you know.",
    ],
    "overpayment": [
        "I sent you $60 for the chairs, a bit extra for your trouble. No need to send anything back!",
        "Your refund of $23.50 has been issued to your card and may take 3 to 5 days to appear.",
    ],
    "purchase alert with a link": [
        "Purchase of $54.20 at Target on your card ending 4411. If you didn't make this purchase, call the number on the back of your card.",
        "Your order has been placed! Track it or cancel it any time in the app. Thanks for shopping with us.",
        "You were charged $9.99 for your monthly plan. Manage or cancel your subscription at https://www.netflix.com/account",
    ],
    "investment pitch": [
        "Started investing $50 a month in an index fund this year. No guarantees, but it's a start.",
        "Your retirement statement is ready. Past performance does not guarantee future returns.",
    ],
}


@pytest.mark.parametrize("tactic, text", [(t, x) for t, xs in SCAMS.items() for x in xs])
def test_tactic_is_caught(tactic, text):
    assert _structure(text) and _flagged(text), assess_message(text)


@pytest.mark.parametrize("tactic, text", [(t, x) for t, xs in LEGITIMATE.items() for x in xs])
def test_legitimate_counterexample_is_not_flagged(tactic, text):
    assert not _flagged(text), assess_message(text)


# --- 7. Openers with no request are a known limit --------------------------------------------


@pytest.mark.parametrize("text", [
    "Hi, is this Kevin?",
    "Hey stranger! Are you still in Denver?",
    "Hello, sorry to bother you, is this the right number for Ms. Lee?",
])
def test_openers_with_no_request_are_not_caught(text):
    # On purpose: with nothing asked for, there is nothing to tell a scam from a
    # wrong number. The README lists this as a known limit.
    assert not _flagged(text)


# --- heldout_v2 stays as written before the fix ---------------------------------------------


def test_heldout_v2_is_unchanged_since_it_was_frozen():
    frozen = json.loads((DATA_DIR / "v2_before.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((DATA_DIR / "heldout_v2.jsonl").read_bytes()).hexdigest()
    assert digest == frozen["heldout_v2_sha256"]
