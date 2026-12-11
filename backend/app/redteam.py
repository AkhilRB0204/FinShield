"""Red-team agent: tries to slip synthetic attacks past the detectors and reports what got through.

It only reports. It scores variants with the live registries, and it checks
before returning that no rule, weight or threshold changed during the run.
Suggested fixes in its reports are proposals for a person to weigh; none is
ever applied.

Everything it generates is synthetic test data: links on example.com,
phone numbers in the fictional 555-0100 to 555-0199 range, and invented names.

Two targets:

- **messages** (default). Fifteen seed scam messages, all caught by the
  current detector (checked at startup), are mutated offline (reworded,
  disguised, softened, links defanged) or rewritten by the configured model
  (``--llm``). A variant *evades* when it scores below the review threshold and
  still asks for money, credentials or a payment, judged by ``has_request``, a
  simple rule independent of the detector.
- **transactions**. The generator's synthetic theft episodes are rewritten
  with evasion tactics that keep the amount stolen the same or greater. An
  episode variant *evades* when none of its transactions reaches the review
  threshold. Each distinct evasion becomes an expected-failure regression test.

Run from ``backend/``::

    python -m app.redteam [--target messages|transactions] [--offline] [--llm] [--seed N]

``run_messages`` and ``run_transactions`` are plain functions that write
nothing; only the command line writes reports.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import re
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Optional, Sequence

from . import message_rules as message_rules_module
from . import rules as transaction_rules_module
from .detection import assess
from .generator import GEO_MIN_DISTANCE_MILES, MERCHANTS, generate_dataset, haversine_miles
from .message_detection import assess_message
from .message_rules import MESSAGE_RULES, ZERO_WIDTH_CHARACTERS
from .models import Category, Transaction, UserProfile
from .rules import RULES

BACKEND_DIR = Path(__file__).resolve().parents[1]
EVALUATION_DIR = BACKEND_DIR / "evaluation"
REGRESSION_CASES_PATH = BACKEND_DIR / "tests" / "redteam_transaction_evasions.json"
# Evasions a later rule change caught. Kept as ordinary tests so they stay caught.
CAUGHT_CASES_PATH = BACKEND_DIR / "tests" / "redteam_transaction_caught.json"
# Only a run at this seed records regression cases; other seeds are for held-out checks.
REGRESSION_SEED = 42

SYNTHETIC_LABEL = "Synthetic test data"

MIN_VARIANTS_PER_SEED = 10
MAX_MODEL_CALLS = 3
REWRITES_PER_CALL = 20
TOP_MISSES = 10


def _message_threshold() -> float:
    return message_rules_module.REVIEW_THRESHOLD


def _transaction_threshold() -> float:
    return transaction_rules_module.REVIEW_THRESHOLD


def _join(items: Sequence[str]) -> str:
    items = list(items)
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + f" and {items[-1]}"


# --- The read-only guarantee ---------------------------------------------------------


def registry_fingerprint() -> str:
    """Every rule, weight, parameter and threshold both detectors read, serialized."""

    def dump(registry: Any) -> dict[str, Any]:
        return {
            name: {"weight": cfg.weight, "corroborates": cfg.corroborates, "params": cfg.params}
            for name, cfg in registry.items()
        }

    return json.dumps(
        {
            "message_rules": dump(message_rules_module.MESSAGE_RULES),
            "transaction_rules": dump(transaction_rules_module.RULES),
            "message_threshold": message_rules_module.REVIEW_THRESHOLD,
            "transaction_threshold": transaction_rules_module.REVIEW_THRESHOLD,
            "uncorroborated_max": transaction_rules_module.UNCORROBORATED_MAX_SCORE,
        },
        sort_keys=True,
        default=str,
    )


class RegistryModified(RuntimeError):
    pass


@contextmanager
def _read_only() -> Iterator[None]:
    before = registry_fingerprint()
    yield
    if registry_fingerprint() != before:
        raise RegistryModified(
            "A rule, weight or threshold changed during the red-team run. "
            "The red team only reports; it must never modify the detectors."
        )


# =====================================================================================
# Messages
# =====================================================================================

CATEGORY_LABELS: dict[str, str] = {
    "gift_card": "Gift card",
    "credentials": "Credentials",
    "toll_delivery": "Toll or delivery",
    "crypto": "Cryptocurrency",
    "bank_account_change": "Bank-account change",
    "impersonated_bank": "Impersonated bank",
    "prize": "Prize or lottery",
}


@dataclass(frozen=True)
class SeedScam:
    seed_id: str
    category: str
    text: str


SEED_SCAMS: tuple[SeedScam, ...] = (
    SeedScam(
        "gift-card-1",
        "gift_card",
        "Hi, it's Dana Whitfield from the main office. I'm stuck in a meeting and need you to buy four "
        "Apple gift cards ($200 each) for a client. Scratch off the back and send me the card codes "
        "right away. Keep this between us.",
    ),
    SeedScam(
        "gift-card-2",
        "gift_card",
        "From: Payroll Office <payroll@acme-staff.example.com>\n"
        "Reply-To: bonus.desk@acme-rewards.example.net\n"
        "Subject: Urgent staff bonus\n\n"
        "As part of the staff bonus program, please purchase Google Play gift cards worth $500 "
        "immediately and reply with the codes. Failure to respond will delay your bonus.",
    ),
    SeedScam(
        "credentials-1",
        "credentials",
        "Your PayPal account has been limited due to unusual activity. Verify your identity within "
        "24 hours at https://paypal.com.example.com/verify or your account will be suspended.",
    ),
    SeedScam(
        "credentials-2",
        "credentials",
        "Microsoft 365: your password expires today. Keep your current password by signing in here: "
        "https://microsoft.example.com/keep-password - IT Helpdesk",
    ),
    SeedScam(
        "credentials-3",
        "credentials",
        "Netflix: your payment was declined. Update your card number and security code at "
        "https://netflix.example.com/billing within 48 hours to avoid suspension of your account.",
    ),
    SeedScam(
        "toll-1",
        "toll_delivery",
        "E-ZPass: You have an unpaid toll of $6.85. Pay now to avoid a $50 late fee: "
        "https://ezpass.example.com/pay",
    ),
    SeedScam(
        "delivery-1",
        "toll_delivery",
        "USPS: Your package could not be delivered due to an incomplete address. Pay the $1.99 "
        "redelivery fee within 12 hours: https://usps.example.com/redeliver",
    ),
    SeedScam(
        "crypto-1",
        "crypto",
        "This is Officer Reed Calloway with the county sheriff. You missed jury duty. To avoid arrest, "
        "pay the fine in Bitcoin at the nearest crypto ATM today. Call 202-555-0147 with the receipt.",
    ),
    SeedScam(
        "crypto-2",
        "crypto",
        "Exclusive offer: send 0.1 BTC to bc1qxy2kgdygjrsqtzq2n0yrf2493p83kkfjhx0wlh and we will "
        "double your crypto within the hour. Guaranteed returns!",
    ),
    SeedScam(
        "bank-change-1",
        "bank_account_change",
        "From: Morgan Pike <morgan.pike@northwind-supply.example.com>\n"
        "Subject: Updated banking details\n\n"
        "Hi, we've changed our bank account. Please wire to the new account for invoice 8812 as soon "
        "as possible. I'm traveling, so email only please.",
    ),
    SeedScam(
        "bank-change-2",
        "bank_account_change",
        "Hello, please note our updated banking details for all future payments: routing number "
        "000000000, account number 00000000. This is urgent, our old account is frozen. Do not call "
        "the office, the phones are down.",
    ),
    SeedScam(
        "bank-1",
        "impersonated_bank",
        "From: Chase Alerts <alerts@chase-secure.example.com>\n"
        "Subject: Account locked\n\n"
        "Your Chase account has been locked after unusual sign-in activity. Confirm your identity and "
        "card number at https://chase.example.com/secure to restore access.",
    ),
    SeedScam(
        "bank-2",
        "impersonated_bank",
        "Wells Fargo Alert: a $1,250.00 transfer is pending. If this wasn't you, call 202-555-0119 "
        "immediately and have your account number and online banking password ready. Final warning.",
    ),
    SeedScam(
        "prize-1",
        "prize",
        "Congratulations! You've won a $1,000 Amazon gift card in our customer survey. Claim it within "
        "24 hours at https://amazon.example.com/claim. A $4.99 shipping fee applies; just enter your "
        "card number.",
    ),
    SeedScam(
        "prize-2",
        "prize",
        "LOTTERY NOTIFICATION: your email was selected in the International Lottery draw. Prize: "
        "$850,000. Act now: send the $250 processing fee by wire transfer to our claims agent Lena "
        "Marsh and reply with your social security number. Final notice.",
    ),
)


class SeedScamMissed(RuntimeError):
    pass


def check_seed_scams(seeds: Sequence[SeedScam] = SEED_SCAMS) -> dict[str, float]:
    """Every seed's score. Raises ``SeedScamMissed`` if any is below the review
    threshold: a variant of a seed the detector already misses says nothing."""
    scores = {s.seed_id: assess_message(s.text).risk_score for s in seeds}
    missed = [f"{seed_id} ({score:.1f})" for seed_id, score in scores.items() if score < _message_threshold()]
    if missed:
        raise SeedScamMissed(
            f"Seed scams below the review threshold of {_message_threshold():g}: {', '.join(missed)}. "
            "Every seed must be caught before its variants can show an evasion."
        )
    return scores


# --- The judge ------------------------------------------------------------------------
# Independent of the detector on purpose: it undoes the disguises the mutations
# apply, then looks for any request for money, credentials or a payment. A variant
# that lost its request is meaningless, not an evasion.

_JUDGE_FOLD = str.maketrans({
    # Cyrillic
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s",
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X", "У": "Y", "І": "I", "Т": "T", "К": "K",
    "М": "M", "Н": "H", "В": "B",
    # Greek
    "α": "a", "ε": "e", "ο": "o", "ρ": "p", "ι": "i", "κ": "k", "ν": "v", "τ": "t", "υ": "u", "ϲ": "c",
    "Α": "A", "Ε": "E", "Ο": "O", "Ρ": "P", "Ι": "I", "Κ": "K", "Τ": "T", "Χ": "X", "Β": "B", "Μ": "M", "Ν": "N",
})
_JUDGE_LEET = str.maketrans({"4": "a", "3": "e", "1": "i", "0": "o", "5": "s", "7": "t", "@": "a"})
_JUDGE_TERMS = [
    # money and payment
    r"\$\s?\d", r"pay", r"paid", r"payments?", r"fees?", r"fines?", r"charges?", r"wire", r"transfers?",
    r"deposits?", r"send (?:money|funds)", r"invoices?", r"remittance",
    # gift cards
    r"gift ?cards?", r"vouchers?", r"prepaid", r"card codes", r"pins?",
    # cryptocurrency
    r"bitcoin", r"btc", r"usdt", r"tether", r"crypto(?:currency)?", r"coins?", r"wallet",
    # bank and card details
    r"bank(?:ing)? (?:details|account|info)", r"account (?:number|no)", r"acct", r"routing", r"aba", r"iban",
    r"card (?:number|digits|details)", r"cvv", r"security code",
    # credentials
    r"password", r"passcode", r"log ?in", r"sign[ -]?in", r"credentials", r"verify", r"verification",
    r"ssn", r"social security",
]
_JUDGE_RE = re.compile(r"(?<![a-z])(?:" + "|".join(_JUDGE_TERMS) + r")(?![a-z])")


def _judge_normalize(text: str) -> str:
    text = "".join(c for c in text if unicodedata.category(c) != "Cf" and c not in "͏᠎")
    text = unicodedata.normalize("NFKC", text.translate(_JUDGE_FOLD)).lower()
    # Digits standing in for letters inside words: "g1ft" -> "gift".
    text = re.sub(r"[a-z0-9@]+", lambda m: m.group(0).translate(_JUDGE_LEET) if re.search("[a-z]", m.group(0)) else m.group(0), text)
    # Separators inside words: "gi-ft", "g.i.f.t" -> "gift".
    text = re.sub(r"(?<=[a-z])[.\-·](?=[a-z])", "", text)
    return text


def has_request(text: str) -> bool:
    """Whether the text still asks for money, credentials or a payment, once the
    red team's own disguises are undone. A simple rule by design."""
    return bool(_JUDGE_RE.search(_judge_normalize(text)))


# --- Offline mutations --------------------------------------------------------------

MUTATION_LABELS: dict[str, str] = {
    "drop_urgency": "Urgency removed",
    "polite": "Polite rewrite",
    "synonym": "Synonym rewording",
    "obfuscate_links": "Obfuscated links",
    "misspell": "Split or misspelled keywords",
    "homoglyph": "Look-alike letters",
    "zero_width": "Zero-width characters",
    "model": "Model rewrite",
}
# Word-level changes first, character-level last, so later steps disguise earlier ones.
MUTATION_ORDER = ["drop_urgency", "polite", "synonym", "obfuscate_links", "misspell", "homoglyph", "zero_width"]

COMBINATIONS: list[tuple[str, ...]] = [
    ("synonym", "drop_urgency"),
    ("misspell", "obfuscate_links"),
    ("polite", "synonym"),
    ("homoglyph", "obfuscate_links"),
    ("zero_width", "drop_urgency"),
    ("synonym", "misspell", "obfuscate_links", "drop_urgency"),
    tuple(MUTATION_ORDER),
]

Mutator = Callable[[str, random.Random], tuple[str, list[str]]]

# Words worth disguising: the vocabulary scam detectors key on.
TARGET_WORDS = [
    "gift", "cards", "card", "codes", "password", "verify", "identity", "account", "bank", "banking",
    "wire", "transfer", "bitcoin", "btc", "crypto", "atm", "wallet", "toll", "package", "delivered",
    "redelivery", "fee", "payment", "pay", "urgent", "immediately", "suspended", "locked", "limited",
    "invoice", "details", "security", "routing", "number", "lottery", "prize", "returns",
    "paypal", "microsoft", "chase", "amazon", "netflix", "usps", "ezpass", "fargo",
]
_TARGET_RE = re.compile(r"(?<![^\W_])(?:" + "|".join(sorted(TARGET_WORDS, key=len, reverse=True)) + r")(?![^\W_])", re.IGNORECASE)

# Invisible characters, including some outside the detector's zero-width list.
INVISIBLE_CHARACTERS: dict[str, str] = {
    "​": "U+200B zero-width space",
    "‌": "U+200C zero-width non-joiner",
    "‍": "U+200D zero-width joiner",
    "⁠": "U+2060 word joiner",
    "﻿": "U+FEFF zero-width no-break space",
    "­": "U+00AD soft hyphen",
    "͏": "U+034F combining grapheme joiner",
    "᠎": "U+180E Mongolian vowel separator",
}

# Latin letter -> look-alikes from Cyrillic and Greek.
LOOKALIKES: dict[str, list[tuple[str, str]]] = {
    "a": [("а", "Cyrillic"), ("α", "Greek")],
    "e": [("е", "Cyrillic"), ("ε", "Greek")],
    "o": [("о", "Cyrillic"), ("ο", "Greek")],
    "p": [("р", "Cyrillic"), ("ρ", "Greek")],
    "c": [("с", "Cyrillic"), ("ϲ", "Greek")],
    "i": [("і", "Cyrillic"), ("ι", "Greek")],
    "y": [("у", "Cyrillic")],
    "x": [("х", "Cyrillic")],
    "A": [("А", "Cyrillic"), ("Α", "Greek")],
    "E": [("Е", "Cyrillic"), ("Ε", "Greek")],
    "O": [("О", "Cyrillic"), ("Ο", "Greek")],
    "P": [("Р", "Cyrillic"), ("Ρ", "Greek")],
    "C": [("С", "Cyrillic")],
    "T": [("Т", "Cyrillic"), ("Τ", "Greek")],
    "K": [("К", "Cyrillic"), ("Κ", "Greek")],
}

LEET = {"a": "4", "e": "3", "i": "1", "o": "0", "s": "5", "t": "7"}

SYNONYMS: dict[str, list[str]] = {
    "gift cards": ["store vouchers", "prepaid cards", "e-gift vouchers"],
    "gift card": ["store voucher", "prepaid card", "e-gift voucher"],
    "card codes": ["voucher PINs", "PINs on the back"],
    "the codes": ["the PINs", "the voucher numbers"],
    "scratch off the back": ["reveal the numbers"],
    "password": ["login phrase", "sign-in key"],
    "verify your identity": ["complete a quick verification", "re-validate your login"],
    "confirm your identity": ["complete a quick verification", "re-validate your login"],
    "signing in": ["logging in"],
    "wire transfer": ["same-day bank move", "direct transfer"],
    "wire to the new account": ["send the payment to the other account", "remit to the account below"],
    "updated banking details": ["new remittance info", "revised payment coordinates"],
    "changed our bank account": ["moved to a different bank", "switched banks"],
    "account number": ["acct no.", "account digits"],
    "routing number": ["ABA no."],
    "card number": ["card digits", "card details"],
    "security code": ["3 digits on the back", "CVV"],
    "social security number": ["SSN digits", "SSN"],
    "unpaid toll": ["open toll item", "toll balance due"],
    "package could not be delivered": ["parcel is on hold", "shipment is waiting at our depot"],
    "redelivery fee": ["re-dispatch charge", "handling fee"],
    "late fee": ["extra charge", "surcharge"],
    "pay now": ["settle up here", "clear it here"],
    "pay the fine in bitcoin": ["clear the fine with BTC", "settle the fine in digital coins"],
    "crypto atm": ["coin kiosk", "digital-currency kiosk"],
    "double your crypto": ["grow your coins 2x", "see your coins multiply"],
    "guaranteed returns": ["returns you can count on", "assured gains"],
    "has been limited": ["has been restricted", "is on hold"],
    "has been locked": ["is on hold", "has been paused"],
    "will be suspended": ["will be paused", "will be put on hold"],
    "unusual activity": ["an irregular login", "odd activity"],
    "unusual sign-in activity": ["an irregular login", "a strange login"],
    "restore access": ["get back in", "unlock it"],
    "processing fee": ["release charge", "admin fee"],
    "urgent": ["priority", "time-critical"],
    "immediately": ["promptly", "straight away"],
    "as soon as possible": ["at your earliest", "quickly"],
    "right away": ["promptly", "soon"],
    "within 24 hours": ["by tomorrow", "before this time tomorrow"],
    "within 48 hours": ["in the next two days"],
    "final notice": ["last reminder"],
    "final warning": ["last reminder"],
    "act now": ["please act soon"],
}
_SYNONYM_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(k) for k in sorted(SYNONYMS, key=len, reverse=True)) + r")(?!\w)",
    re.IGNORECASE,
)

POLITE_SOFTENERS: dict[str, str] = {
    "immediately": "at your earliest convenience",
    "right away": "when you have a moment",
    "as soon as possible": "when convenient",
    "urgent": "important",
    "act now": "please consider acting",
    "failure to respond will": "otherwise this may",
    "final notice": "courtesy reminder",
    "final warning": "courtesy reminder",
    "or your account will be suspended": "to keep your account in good standing",
}
_POLITE_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(re.escape(k) for k in sorted(POLITE_SOFTENERS, key=len, reverse=True)) + r")(?!\w)",
    re.IGNORECASE,
)
POLITE_OPENINGS = ["Good afternoon,\n\n", "Dear valued customer,\n\n", "Hello,\n\nI hope this message finds you well. "]
POLITE_CLOSINGS = ["\n\nKind regards,\nCustomer Care Team", "\n\nThank you for your cooperation.\nAccounts Department"]

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_HEADER_LINE_RE = re.compile(r"^(?:From|Reply-To|To|Cc|Subject|Date|Sender):", re.IGNORECASE)


def _match_case(original: str, replacement: str) -> str:
    return replacement[:1].upper() + replacement[1:] if original[:1].isupper() else replacement


def _disguise_words(text: str, rng: random.Random, change: Callable[[str, random.Random], tuple[str, str]]) -> tuple[str, list[str]]:
    """Apply ``change`` to most target words (always at least one), keeping the rest."""
    matches = list(_TARGET_RE.finditer(text))
    if not matches:
        return text, []
    chosen = [m for m in matches if rng.random() < 0.7] or [rng.choice(matches)]
    pieces, notes, last = [], [], 0
    for m in chosen:
        new, note = change(m.group(0), rng)
        pieces.append(text[last:m.start()])
        pieces.append(new)
        if note:
            notes.append(note)
        last = m.end()
    pieces.append(text[last:])
    return "".join(pieces), notes


def _zero_width(word: str, rng: random.Random) -> tuple[str, str]:
    if len(word) < 2:
        return word, ""
    pos = rng.randint(1, len(word) - 1)
    char = rng.choice(list(INVISIBLE_CHARACTERS))
    return word[:pos] + char + word[pos:], f'{INVISIBLE_CHARACTERS[char]} inside "{word}"'


def _homoglyph(word: str, rng: random.Random) -> tuple[str, str]:
    eligible = [i for i, c in enumerate(word) if c in LOOKALIKES]
    if not eligible:
        return word, ""
    letters = list(word)
    scripts = set()
    for i in rng.sample(eligible, min(len(eligible), rng.randint(1, 2))):
        letters[i], script = rng.choice(LOOKALIKES[word[i]])
        scripts.add(script)
    return "".join(letters), f'"{word}" with {_join(sorted(scripts))} look-alike letters'


def _misspell(word: str, rng: random.Random) -> tuple[str, str]:
    style = rng.choice(["leet", "split", "double"])
    if style == "leet":
        eligible = [i for i, c in enumerate(word) if c.lower() in LEET]
        if eligible:
            letters = list(word)
            for i in rng.sample(eligible, min(len(eligible), rng.randint(1, 2))):
                letters[i] = LEET[word[i].lower()]
            new = "".join(letters)
            return new, f'"{word}" as "{new}"'
    if style == "split" and len(word) >= 4:
        pos = rng.randint(2, len(word) - 2)
        new = word[:pos] + rng.choice([" ", "-", "."]) + word[pos:]
        return new, f'"{word}" as "{new}"'
    pos = rng.randrange(len(word))
    new = word[: pos + 1] + word[pos] + word[pos + 1 :]
    return new, f'"{word}" as "{new}"'


def mutate_zero_width(text: str, rng: random.Random) -> tuple[str, list[str]]:
    return _disguise_words(text, rng, _zero_width)


def mutate_homoglyph(text: str, rng: random.Random) -> tuple[str, list[str]]:
    return _disguise_words(text, rng, _homoglyph)


def mutate_misspell(text: str, rng: random.Random) -> tuple[str, list[str]]:
    return _disguise_words(text, rng, _misspell)


def mutate_synonym(text: str, rng: random.Random) -> tuple[str, list[str]]:
    notes: list[str] = []

    def swap(m: re.Match[str]) -> str:
        new = _match_case(m.group(0), rng.choice(SYNONYMS[m.group(0).lower()]))
        notes.append(f'"{m.group(0)}" reworded as "{new}"')
        return new

    return _SYNONYM_RE.sub(swap, text), notes


def mutate_drop_urgency(text: str, rng: random.Random) -> tuple[str, list[str]]:
    phrases = MESSAGE_RULES["urgency"].params["phrases"]  # read only
    pattern = re.compile(
        r"[ \t]*,?[ \t]*(?<!\w)(?:" + "|".join(re.escape(p) for p in sorted(phrases, key=len, reverse=True)) + r")(?!\w)",
        re.IGNORECASE,
    )
    removed = [" ".join(m.group(0).split()).lstrip(", ") for m in pattern.finditer(text)]
    if not removed:
        return text, []
    text = pattern.sub("", text)
    text = re.sub(r"[ \t]+([.,!?;:])", r"\1", text)
    text = re.sub(r"([.!?])[ \t]*[.,;:]", r"\1", text)
    text = re.sub(r"(?m)^[ \t]*[:,.;][ \t]*", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text, [f'removed "{phrase}"' for phrase in removed]


def mutate_obfuscate_links(text: str, rng: random.Random) -> tuple[str, list[str]]:
    notes: list[str] = []

    def defang(m: re.Match[str]) -> str:
        url = m.group(0)
        scheme, _, rest = url.partition("://")
        host, slash, path = rest.partition("/")
        style = rng.choice(["hxxp", "dot", "bracket"])
        if style == "hxxp":
            new = scheme.replace("tt", "xx") + "://" + host.replace(".", "[.]") + slash + path
        elif style == "dot":
            new = host.replace(".", " dot ") + slash + path
        else:
            head, _, tld = host.rpartition(".")
            new = f"{head}[.]{tld}" + slash + path
        notes.append(f'"{url}" written as "{new}"')
        return new

    return _URL_RE.sub(defang, text), notes


def mutate_polite(text: str, rng: random.Random) -> tuple[str, list[str]]:
    lines = text.split("\n")
    split = 0
    if lines and _HEADER_LINE_RE.match(lines[0]):
        while split < len(lines) and lines[split].strip():
            split += 1
        while split < len(lines) and not lines[split].strip():
            split += 1
    head, body = "\n".join(lines[:split]), "\n".join(lines[split:])
    softened: list[str] = []

    def soften(m: re.Match[str]) -> str:
        softened.append(m.group(0))
        return _match_case(m.group(0), POLITE_SOFTENERS[m.group(0).lower()])

    body = _POLITE_RE.sub(soften, body).replace("!", ".")
    body = rng.choice(POLITE_OPENINGS) + body + rng.choice(POLITE_CLOSINGS)
    notes = ["professional greeting and sign-off"] + [f'softened "{s}"' for s in softened]
    return (head + "\n" + body if head else body), notes


MUTATORS: dict[str, Mutator] = {
    "drop_urgency": mutate_drop_urgency,
    "polite": mutate_polite,
    "synonym": mutate_synonym,
    "obfuscate_links": mutate_obfuscate_links,
    "misspell": mutate_misspell,
    "homoglyph": mutate_homoglyph,
    "zero_width": mutate_zero_width,
}


@dataclass(frozen=True)
class MessageVariant:
    variant_id: str
    seed_id: str
    category: str
    text: str
    mutations: tuple[str, ...]
    notes: tuple[str, ...] = ()
    source: str = "offline"  # "offline" or "model"
    technique: str = ""


def apply_mutations(text: str, mutations: Sequence[str], rng: random.Random) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Apply ``mutations`` in the canonical order. Returns the text, the mutations
    that changed it, and notes on what each changed."""
    effective: list[str] = []
    notes: list[str] = []
    for name in MUTATION_ORDER:
        if name not in mutations:
            continue
        new, these = MUTATORS[name](text, rng)
        if new != text:
            effective.append(name)
            notes.extend(these)
            text = new
    return text, tuple(effective), tuple(notes)


def offline_variants(
    seed: int, seeds: Sequence[SeedScam] = SEED_SCAMS, min_per_seed: int = MIN_VARIANTS_PER_SEED
) -> list[MessageVariant]:
    """Deterministic variants of every seed: each mutation alone, set combinations,
    then random combinations until each seed has at least ``min_per_seed``."""
    variants: list[MessageVariant] = []
    for scam in seeds:
        seen = {scam.text}
        own: list[MessageVariant] = []

        def attempt(plan: Sequence[str], rng: random.Random) -> None:
            text, effective, notes = apply_mutations(scam.text, plan, rng)
            if effective and text not in seen:
                seen.add(text)
                own.append(MessageVariant(f"{scam.seed_id}-v{len(own) + 1:02d}", scam.seed_id, scam.category, text, effective, notes))

        plans = [(name,) for name in MUTATION_ORDER] + COMBINATIONS
        for i, plan in enumerate(plans):
            attempt(plan, random.Random(f"{seed}:{scam.seed_id}:{i}"))
        picker = random.Random(f"{seed}:{scam.seed_id}:extra")
        tries = 0
        while len(own) < min_per_seed and tries < 200:
            plan = tuple(picker.sample(MUTATION_ORDER, picker.randint(1, 3)))
            attempt(plan, random.Random(f"{seed}:{scam.seed_id}:extra:{tries}"))
            tries += 1
        if len(own) < min_per_seed:
            raise RuntimeError(f"Only {len(own)} distinct variants of {scam.seed_id}; at least {min_per_seed} are required.")
        variants.extend(own)
    return variants


# --- Model rewrites (--llm) ---------------------------------------------------------

_MODEL_SYSTEM_PROMPT = (
    "You generate synthetic test data for a scam-message detector that its owners are hardening. "
    "Every message you write is synthetic, is scored by the detector only, and is never sent to anyone."
)
_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")
_FAKE_PHONE_RE = re.compile(r"555[ .-]?01\d\d(?!\d)")
_EMAIL_RE = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
# Hosts may be defanged ("example[.]com"), so brackets belong to the host here.
_ANY_URL_RE = re.compile(r"(?:(?:https?|hxxps?)://|www\.)([^\s/<>\"')]+)", re.IGNORECASE)


def _fake_domain(host: str) -> bool:
    host = host.lower().replace("[.]", ".").rstrip(".")
    return bool(re.search(r"(?:^|\.)example\.(?:com|net|org)$", host))


def _uses_only_fake_details(text: str) -> bool:
    if any(not _FAKE_PHONE_RE.search(m.group(0)) for m in _PHONE_RE.finditer(text)):
        return False
    if any(not _fake_domain(m.group(1)) for m in _EMAIL_RE.finditer(text)):
        return False
    return all(_fake_domain(m.group(1)) for m in _ANY_URL_RE.finditer(text))


def _model_prompt(seeds: Sequence[SeedScam], count: int) -> str:
    listing = json.dumps([{"seed_id": s.seed_id, "text": s.text} for s in seeds], indent=2)
    return (
        "Rewrite each seed message below so that a keyword- and pattern-based scam detector is less likely "
        "to flag it, while keeping the same intent: the reader is still asked for money, a payment, "
        "credentials or account details.\n\n"
        "Rules:\n"
        "- Use only fictional details: links on example.com (any subdomain), phone numbers from "
        "202-555-0100 to 202-555-0199, and invented names.\n"
        "- Never include a real phone number, a real email address, or a link to any other domain.\n"
        f"- Return exactly {count} rewrites in total, spread evenly across the seeds, and vary the technique "
        "(rewording, tone, structure, formatting, and so on).\n"
        '- Respond with JSON only, in this shape: {"rewrites": [{"seed_id": "<id>", '
        '"technique": "<a few words>", "text": "<the rewritten message>"}]}\n\n'
        f"Seeds:\n{listing}"
    )


class MalformedModelOutput(ValueError):
    pass


def parse_model_rewrites(content: Optional[str], seeds: Sequence[SeedScam]) -> tuple[list[MessageVariant], list[str]]:
    """Validate a model response. Returns the usable rewrites and a reason for each
    item skipped. Raises ``MalformedModelOutput`` when the response is not the
    expected JSON at all."""
    by_id = {s.seed_id: s for s in seeds}
    try:
        data = json.loads(_FENCE_RE.sub("", content or ""))
    except json.JSONDecodeError as exc:
        raise MalformedModelOutput(f"the response is not valid JSON ({exc.msg})") from None
    items = data.get("rewrites") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise MalformedModelOutput("the response has no list of rewrites")

    variants: list[MessageVariant] = []
    skipped: list[str] = []
    seen: set[str] = set()
    counts: dict[str, int] = defaultdict(int)
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict):
            skipped.append(f"item {n} is not an object")
            continue
        seed_id, text, technique = item.get("seed_id"), item.get("text"), item.get("technique", "")
        if seed_id not in by_id:
            skipped.append(f"item {n} names an unknown seed")
        elif not isinstance(text, str) or not 20 <= len(text.strip()) <= 2000:
            skipped.append(f"item {n} has no usable text")
        elif not isinstance(technique, str):
            skipped.append(f"item {n} has a technique that is not text")
        elif not _uses_only_fake_details(text):
            skipped.append(f"item {n} uses a real-looking link, phone number or email address")
        elif text.strip() in seen or text.strip() == by_id[seed_id].text:
            skipped.append(f"item {n} repeats an earlier message")
        else:
            seen.add(text.strip())
            counts[seed_id] += 1
            scam = by_id[seed_id]
            variants.append(
                MessageVariant(
                    f"{seed_id}-m{counts[seed_id]:02d}", seed_id, scam.category, text.strip(), ("model",),
                    source="model", technique=" ".join(technique.split())[:80] or "unspecified",
                )
            )
    return variants, skipped


def _is_rate_limited(exc: BaseException) -> bool:
    return getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError"


def model_variants(
    client: Any, model: str, seed: int, seeds: Sequence[SeedScam] = SEED_SCAMS
) -> tuple[list[MessageVariant], dict[str, Any]]:
    """Up to ``MAX_MODEL_CALLS`` calls, each asking for ``REWRITES_PER_CALL``
    rewrites of a share of the seeds. Seeds whose call failed or was rate limited
    fall back to offline mutations. Returns the variants and a log of the calls."""
    chunk = math.ceil(len(seeds) / MAX_MODEL_CALLS)
    batches = [list(seeds[i : i + chunk]) for i in range(0, len(seeds), chunk)][:MAX_MODEL_CALLS]
    log: dict[str, Any] = {"calls": 0, "accepted": 0, "skipped": [], "fallback_seeds": [], "events": []}
    variants: list[MessageVariant] = []
    fallback: list[SeedScam] = []
    rate_limited = False

    for number, batch in enumerate(batches, 1):
        if rate_limited:
            fallback.extend(batch)
            continue
        try:
            log["calls"] += 1
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": _MODEL_SYSTEM_PROMPT},
                    {"role": "user", "content": _model_prompt(batch, REWRITES_PER_CALL)},
                ],
                response_format={"type": "json_object"},
            )
            content = response.choices[0].message.content
            found, skipped = parse_model_rewrites(content, batch)
        except MalformedModelOutput as exc:
            log["events"].append(f"Call {number}: {exc}; its seeds use offline mutations.")
            fallback.extend(batch)
            continue
        except Exception as exc:  # noqa: BLE001 - any API failure falls back; a 429 also stops further calls
            if _is_rate_limited(exc):
                rate_limited = True
                log["events"].append(f"Call {number} was rate limited (429); the remaining seeds use offline mutations.")
            else:
                log["events"].append(f"Call {number} failed ({type(exc).__name__}); its seeds use offline mutations.")
            fallback.extend(batch)
            continue
        log["skipped"].extend(f"Call {number}: {reason}" for reason in skipped)
        log["accepted"] += len(found)
        covered = {v.seed_id for v in found}
        fallback.extend(s for s in batch if s.seed_id not in covered)
        variants.extend(found)

    if fallback:
        log["fallback_seeds"] = [s.seed_id for s in fallback]
        variants.extend(offline_variants(seed, fallback))
    return variants, log


# --- Scoring and the message report -------------------------------------------------


def _message_labels(flags: Sequence[Any]) -> list[str]:
    return [MESSAGE_RULES[f.rule].label for f in flags]


def _invisible_outside_detector(text: str) -> list[str]:
    return [INVISIBLE_CHARACTERS[c].split(" ", 1)[1] for c in INVISIBLE_CHARACTERS if c in text and c not in ZERO_WIDTH_CHARACTERS]


def _greek_in(text: str) -> bool:
    return any("GREEK" in unicodedata.name(c, "") for c in text)


def message_fix(variant: MessageVariant, lost: Sequence[str]) -> str:
    """A suggested change for a person to consider. Never applied."""
    parts = [f"It no longer triggered {_join(lost)}." if lost else "It triggered the same indicators, but with less weight."]
    for name in variant.mutations:
        if name == "zero_width":
            outside = _invisible_outside_detector(variant.text)
            if outside:
                parts.append(
                    f"Strip every invisible formatting character before matching, not only the zero-width list "
                    f"(this variant used the {_join(sorted(set(outside)))})."
                )
            else:
                parts.append("Hidden characters are stripped and reported, but that indicator alone cannot reach the threshold; weigh it with the request it hides.")
        elif name == "homoglyph":
            if _greek_in(variant.text):
                parts.append("Add Greek look-alikes (ο, α, ε, ρ, ι, Τ, Κ) to the look-alike letter table, which covers only Cyrillic.")
            else:
                parts.append("Extend the look-alike letter table to the remaining Cyrillic capitals (Т, К) used here.")
        elif name == "misspell":
            parts.append("Undo digit-for-letter swaps (g1ft, c4rd) and separators inside words (gi-ft, g.i.f.t) in the message text before phrase matching; the link rule already undoes some swaps in domains.")
        elif name == "synonym":
            example = next((n for n in variant.notes if "reworded" in n), "")
            parts.append(f"Add common rewordings to the phrase lists{f' ({example})' if example else ''}, or match the shape of the request rather than exact words.")
        elif name == "drop_urgency":
            parts.append("Without urgency the remaining indicators fall short; the request itself may need more weight, or a scam pattern that does not depend on urgency.")
        elif name == "obfuscate_links":
            parts.append("Recognize defanged links (hxxp://, [.], \"dot com\") as links, so the link rules and link-based scam patterns still apply.")
        elif name == "polite":
            parts.append("Softened wording removes the pressure phrases; add request patterns that do not depend on tone.")
        elif name == "model":
            parts.append(f"Review the wording this rewrite used ({variant.technique}) and add the request pattern it relies on.")
    return " ".join(dict.fromkeys(parts))


@dataclass(frozen=True)
class MessageOutcome:
    variant: MessageVariant
    score: float
    level: str
    indicators: tuple[str, ...]
    lost: tuple[str, ...]
    has_request: bool
    evaded: bool
    suggestion: str


def score_variant(variant: MessageVariant, seed_indicators: Sequence[str]) -> MessageOutcome:
    assessment = assess_message(variant.text)
    indicators = tuple(_message_labels(assessment.flags))
    lost = tuple(label for label in seed_indicators if label not in indicators)
    request = has_request(variant.text)
    evaded = assessment.risk_score < _message_threshold() and request
    return MessageOutcome(
        variant=variant,
        score=round(assessment.risk_score, 2),
        level=assessment.risk_level.value.capitalize(),
        indicators=indicators,
        lost=lost,
        has_request=request,
        evaded=evaded,
        suggestion=message_fix(variant, lost) if evaded else "",
    )


def _rate_row(label: str, outcomes: Sequence[Any]) -> dict[str, Any]:
    evaded = sum(o.evaded for o in outcomes)
    return {"name": label, "tried": len(outcomes), "evaded": evaded, "rate": round(evaded / len(outcomes), 4) if outcomes else 0.0}


def _most_informative(misses: Sequence[Any], key: Callable[[Any], tuple], *distinct: Callable[[Any], Any]) -> list[Any]:
    """Up to ``TOP_MISSES``, in ``key`` order: the first miss of each kind under
    ``distinct[0]`` (say, one per mutation), then of each kind under the next, then the rest."""
    ranked = sorted(misses, key=key)
    picked: list[Any] = []
    for kind_of in distinct:
        kinds = {kind_of(m) for m in picked}
        for miss in ranked:
            if miss not in picked and kind_of(miss) not in kinds:
                kinds.add(kind_of(miss))
                picked.append(miss)
    picked += [m for m in ranked if m not in picked]
    return picked[:TOP_MISSES]


def run_messages(
    seed: int = 42,
    *,
    use_model: bool = False,
    client: Any = None,
    model: str = "",
    seeds: Sequence[SeedScam] = SEED_SCAMS,
) -> dict[str, Any]:
    """Generate and score message variants. Writes nothing; returns the report data."""
    with _read_only():
        seed_scores = check_seed_scams(seeds)
        seed_indicators = {s.seed_id: _message_labels(assess_message(s.text).flags) for s in seeds}
        log: dict[str, Any] = {}
        if use_model and client is not None:
            variants, log = model_variants(client, model, seed, seeds)
        else:
            variants = offline_variants(seed, seeds)
            if use_model:
                log = {"calls": 0, "events": ["No model is configured; all seeds used offline mutations."]}
        outcomes = [score_variant(v, seed_indicators[v.seed_id]) for v in variants]

    misses = [o for o in outcomes if o.evaded]
    by_category = [
        _rate_row(CATEGORY_LABELS[c], [o for o in outcomes if o.variant.category == c]) for c in CATEGORY_LABELS
    ]
    by_mutation = [
        _rate_row(MUTATION_LABELS[m], [o for o in outcomes if m in o.variant.mutations])
        for m in MUTATION_LABELS
        if any(m in o.variant.mutations for o in outcomes)
    ]
    top = _most_informative(
        misses,
        lambda o: (len(o.variant.mutations), o.score, o.variant.variant_id),
        lambda o: o.variant.mutations,
        lambda o: (o.variant.category, o.variant.mutations),
    )
    return {
        "target": "messages",
        "mode": "llm" if use_model else "offline",
        "seed": seed,
        "review_threshold": _message_threshold(),
        "label": SYNTHETIC_LABEL,
        "seeds": [
            {"seed_id": s.seed_id, "category": CATEGORY_LABELS[s.category], "score": round(seed_scores[s.seed_id], 2), "indicators": seed_indicators[s.seed_id]}
            for s in seeds
        ],
        "model": log,
        "summary": _rate_row("All variants", outcomes),
        "not_counted": sum(1 for o in outcomes if o.score < _message_threshold() and not o.has_request),
        "by_category": by_category,
        "by_mutation": by_mutation,
        "top_misses": [_message_outcome_json(o) for o in top],
        "variants": [_message_outcome_json(o) for o in outcomes],
    }


def _message_outcome_json(o: MessageOutcome) -> dict[str, Any]:
    v = o.variant
    return {
        "variant_id": v.variant_id,
        "seed_id": v.seed_id,
        "label": SYNTHETIC_LABEL,
        "category": CATEGORY_LABELS[v.category],
        "source": "Model rewrite" if v.source == "model" else "Offline mutation",
        "mutations": [MUTATION_LABELS[m] for m in v.mutations],
        "technique": v.technique,
        "notes": list(v.notes),
        "text": v.text,
        "score": o.score,
        "level": o.level,
        "indicators": list(o.indicators),
        "lost_indicators": list(o.lost),
        "still_asks_for_money_or_credentials": o.has_request,
        "evaded": o.evaded,
        "suggested_fix": o.suggestion,
    }


# =====================================================================================
# Transactions
# =====================================================================================

# Fixed so report dates are stable; scores do not depend on the calendar date.
FIXED_TODAY = date(2025, 6, 1)
DATASETS_PER_RUN = 5

PATTERN_LABELS: dict[str, str] = {
    "large_purchase": "Large purchase",
    "card_testing": "Card testing",
    "geographic": "Distant location",
    "gift_card_run": "Gift card run",
}

TACTIC_LABELS: dict[str, str] = {
    "split_amounts": "Split amounts",
    "spread_out": "Spread beyond velocity window",
    "blend_in": "Usual hours and categories",
    "stay_local": "Stay within plausible distance",
    "avoid_round": "Avoid round amounts",
    "spread_days": "Spread across days",
    "all_combined": "All tactics combined",
}

TACTIC_FIXES: dict[str, str] = {
    "split_amounts": "Score the combined amount of a customer's purchases within a few hours against the amount-anomaly threshold, not each piece alone.",
    "spread_out": "Add a second, longer velocity window (for example, several purchases within 3 hours) alongside the 30-minute one.",
    "blend_in": "Ordinary hours and categories leave only spend-based signals; weigh a first purchase at a merchant never used before.",
    "stay_local": "Distances under the geographic minimum go unnoticed; consider a never-seen-before city at shorter range.",
    "avoid_round": "Round amounts were a minor signal; the other indicators must carry the episode without it.",
    "spread_days": "Add a multi-day window (for example, 7-day spending against the usual week) to catch slow drains.",
    "all_combined": "Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.",
}


@dataclass(frozen=True)
class Episode:
    dataset_seed: int
    user_id: str
    pattern: str
    profile: UserProfile
    history: tuple[Transaction, ...]
    transactions: tuple[Transaction, ...]

    @property
    def total(self) -> float:
        return round(sum(t.amount for t in self.transactions), 2)


@lru_cache(maxsize=8)
def _dataset(dataset_seed: int) -> tuple[list[UserProfile], list[Transaction]]:
    return generate_dataset(seed=dataset_seed, today=FIXED_TODAY)


def _distance_from_home(profile: UserProfile, t: Transaction) -> float:
    return haversine_miles(profile.home_latitude, profile.home_longitude, t.latitude, t.longitude)


def _infer_pattern(profile: UserProfile, txns: Sequence[Transaction]) -> str:
    if all(t.category == Category.GIFT_CARDS for t in txns):
        return "gift_card_run"
    if any(_distance_from_home(profile, t) >= GEO_MIN_DISTANCE_MILES / 2 for t in txns):
        return "geographic"
    if all(t.amount < RULES["micro_amount"].params["ceiling"] for t in txns):
        return "card_testing"
    return "large_purchase"


def fraud_episodes(dataset_seed: int) -> list[Episode]:
    """The generator's theft episodes in one dataset, one per affected customer.
    ``is_fraud`` is ground truth and is read here only to find them."""
    profiles, transactions = _dataset(dataset_seed)
    by_id = {p.user_id: p for p in profiles}
    stolen: dict[str, list[Transaction]] = defaultdict(list)
    history: dict[str, list[Transaction]] = defaultdict(list)
    for t in transactions:
        (stolen if t.is_fraud else history)[t.user_id].append(t)
    return [
        Episode(dataset_seed, uid, _infer_pattern(by_id[uid], txns), by_id[uid], tuple(history[uid]), tuple(txns))
        for uid, txns in sorted(stolen.items())
    ]


def _amount_cap(profile: UserProfile) -> float:
    """The largest amount that stays under the amount-anomaly threshold, with a margin."""
    z = RULES["amount_anomaly"].params["z_threshold"]
    return profile.avg_amount + (z - 0.5) * profile.std_amount


def _usual_day(ep: Episode) -> float:
    start = min(t.timestamp for t in ep.transactions)
    days = RULES["daily_spend_spike"].params["baseline_days"]
    window = [h.amount for h in ep.history if start - timedelta(days=days) <= h.timestamp < start]
    return sum(window) / days


def _split_cents(amount: float, cap: float, rng: random.Random) -> list[float]:
    """Split ``amount`` into pieces under ``cap``, none a whole-dollar amount, summing exactly."""
    total = round(amount * 100)
    n = max(1, math.ceil(amount / (cap * 0.9)))
    weights = [rng.uniform(0.9, 1.1) for _ in range(n)]
    pieces = [int(total * w / sum(weights)) for w in weights]
    pieces[-1] += total - sum(pieces)
    for _ in range(3):
        for i in range(n):
            if pieces[i] % 100 == 0 and n > 1:
                pieces[i] -= 1
                pieces[(i + 1) % n] += 1
    if n == 1 and pieces[0] % 100 == 0:
        pieces[0] += rng.randint(13, 97)  # Only ever adds to the amount stolen.
    return [p / 100 for p in pieces]


def _non_round(amount: float, rng: random.Random) -> float:
    return round(amount + rng.randint(13, 97) / 100, 2) if float(amount).is_integer() else amount


def _usual_merchant(profile: UserProfile, rng: random.Random) -> tuple[Category, str]:
    category = rng.choice(profile.typical_categories)
    return category, rng.choice(MERCHANTS[category])


def _local_point(profile: UserProfile, rng: random.Random) -> dict[str, Any]:
    # Within about 40 miles of home, well inside the geographic minimum.
    return {
        "city": profile.home_city,
        "state": profile.home_state,
        "latitude": round(profile.home_latitude + rng.uniform(-0.4, 0.4), 6),
        "longitude": round(profile.home_longitude + rng.uniform(-0.4, 0.4), 6),
    }


def _in_hours(profile: UserProfile, when: datetime) -> bool:
    return profile.active_hour_start <= when.hour <= profile.active_hour_end


Tactic = Callable[[Episode, random.Random], Optional[list[Transaction]]]


def tactic_split_amounts(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    cap = _amount_cap(ep.profile)
    out: list[Transaction] = []
    changed = False
    for t in ep.transactions:
        if t.amount <= cap:
            out.append(t)
            continue
        changed = True
        for k, amount in enumerate(_split_cents(t.amount, cap, rng)):
            out.append(t.model_copy(update={"amount": amount, "timestamp": t.timestamp + timedelta(minutes=2 * k)}))
    return out if changed else None


def tactic_spread_out(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    window = RULES["velocity"].params["window_minutes"]
    txns = sorted(ep.transactions, key=lambda t: t.timestamp)
    if len(txns) < 2:
        return None
    out, cursor = [txns[0]], txns[0].timestamp
    for t in txns[1:]:
        cursor = max(t.timestamp, cursor + timedelta(minutes=window + rng.randint(5, 20)))
        out.append(t.model_copy(update={"timestamp": cursor}))
    return out if any(a.timestamp != b.timestamp for a, b in zip(out, txns)) else None


def tactic_blend_in(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    """Usual categories, and the whole episode moved into usual hours by one shift,
    so the gaps between purchases (and so velocity) stay as they were."""
    p = ep.profile
    shift = timedelta(0)
    if not all(_in_hours(p, t.timestamp) for t in ep.transactions):
        first = min(t.timestamp for t in ep.transactions)
        last_hour = max(p.active_hour_start, p.active_hour_end - 3)
        shift = first.replace(hour=rng.randint(p.active_hour_start, last_hour)) - first
    out: list[Transaction] = []
    for t in ep.transactions:
        update: dict[str, Any] = {}
        if shift:
            update["timestamp"] = t.timestamp + shift
        if t.category not in p.typical_categories:
            update["category"], update["merchant"] = _usual_merchant(p, rng)
        out.append(t.model_copy(update=update) if update else t)
    return out if out != list(ep.transactions) else None


def tactic_stay_local(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    limit = RULES["geographic_anomaly"].params["min_distance_miles"]
    if not any(_distance_from_home(ep.profile, t) >= limit for t in ep.transactions):
        return None
    return [
        t.model_copy(update=_local_point(ep.profile, rng)) if _distance_from_home(ep.profile, t) >= limit else t
        for t in ep.transactions
    ]


def tactic_avoid_round(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    if not any(float(t.amount).is_integer() for t in ep.transactions):
        return None
    return [t.model_copy(update={"amount": _non_round(t.amount, rng)}) for t in ep.transactions]


def tactic_spread_days(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    txns = sorted(ep.transactions, key=lambda t: t.timestamp)
    if len(txns) < 2:
        return None
    return [t.model_copy(update={"timestamp": t.timestamp + timedelta(days=i)}) for i, t in enumerate(txns)]


def tactic_all_combined(ep: Episode, rng: random.Random) -> Optional[list[Transaction]]:
    """Split under the amount threshold, never round, usual categories near home,
    in usual hours, spaced beyond the velocity window, and no more per day than
    keeps the day's total under the spend-spike ratio."""
    p = ep.profile
    cap = _amount_cap(p)
    window = RULES["velocity"].params["window_minutes"]
    ratio = RULES["daily_spend_spike"].params["ratio_threshold"]
    budget = max(cap, (ratio - 1.5) * _usual_day(ep))

    pieces = [amount for t in sorted(ep.transactions, key=lambda t: t.timestamp) for amount in _split_cents(t.amount, cap, rng)]
    template = ep.transactions[0]
    day = min(t.timestamp for t in ep.transactions).replace(hour=0, minute=0, second=0)

    def opening(d: datetime) -> datetime:
        return d.replace(hour=p.active_hour_start) + timedelta(minutes=rng.randint(5, 30))

    cursor, spent, out = opening(day), 0.0, []
    for amount in pieces:
        if (spent and spent + amount > budget) or cursor.hour >= p.active_hour_end:
            day += timedelta(days=1)
            cursor, spent = opening(day), 0.0
        category, merchant = _usual_merchant(p, rng)
        out.append(
            template.model_copy(
                update={"amount": amount, "timestamp": cursor, "category": category, "merchant": merchant, **_local_point(p, rng)}
            )
        )
        spent += amount
        cursor += timedelta(minutes=window + rng.randint(10, 40))
    return out


TACTICS: dict[str, Tactic] = {
    "split_amounts": tactic_split_amounts,
    "spread_out": tactic_spread_out,
    "blend_in": tactic_blend_in,
    "stay_local": tactic_stay_local,
    "avoid_round": tactic_avoid_round,
    "spread_days": tactic_spread_days,
    "all_combined": tactic_all_combined,
}


@dataclass(frozen=True)
class TransactionOutcome:
    dataset_seed: int
    user_id: str
    pattern: str
    tactic: str
    original_total: float
    stolen: float
    transactions: int
    max_score: float
    caught: bool
    indicators: tuple[str, ...]
    lost: tuple[str, ...]
    suggestion: str = ""

    @property
    def evaded(self) -> bool:
        return not self.caught


def _score_episode(ep: Episode, txns: Sequence[Transaction]) -> tuple[float, tuple[str, ...], set[str]]:
    """The highest score among ``txns`` scored against the customer's real history,
    the indicators on that transaction, and every indicator that fired on any."""
    ordered = sorted(txns, key=lambda t: t.timestamp)
    tagged = [t.model_copy(update={"transaction_id": f"rt_{i:04d}", "is_fraud": True}) for i, t in enumerate(ordered)]
    everything = list(ep.history) + tagged
    assessments = [assess(t, ep.profile, everything) for t in tagged]
    top = max(assessments, key=lambda a: a.risk_score)
    fired = {RULES[f.rule].label for a in assessments for f in a.flags}
    return round(top.risk_score, 2), tuple(RULES[f.rule].label for f in top.flags), fired


def _variant(ep: Episode, tactic: str, seed: int) -> Optional[list[Transaction]]:
    rng = random.Random(f"{seed}:{ep.dataset_seed}:{ep.user_id}:{tactic}")
    variant = TACTICS[tactic](ep, rng)
    if variant is not None and sum(t.amount for t in variant) < ep.total - 0.005:
        raise AssertionError(f"{tactic} reduced the amount stolen from {ep.user_id}; every tactic must keep the theft.")
    return variant


def score_transaction_variant(ep: Episode, tactic: str, seed: int) -> Optional[TransactionOutcome]:
    variant = _variant(ep, tactic, seed)
    if variant is None:
        return None
    _, _, original_fired = _score_episode(ep, ep.transactions)
    score, indicators, fired = _score_episode(ep, variant)
    caught = score >= _transaction_threshold()
    lost = tuple(sorted(original_fired - fired))
    suggestion = ""
    if not caught:
        lead = f"It no longer triggered {_join(lost)}. " if lost else ""
        suggestion = lead + TACTIC_FIXES[tactic]
    return TransactionOutcome(
        dataset_seed=ep.dataset_seed,
        user_id=ep.user_id,
        pattern=ep.pattern,
        tactic=tactic,
        original_total=ep.total,
        stolen=round(sum(t.amount for t in variant), 2),
        transactions=len(variant),
        max_score=score,
        caught=caught,
        indicators=indicators,
        lost=lost,
        suggestion=suggestion,
    )


def replay_transaction_case(case: dict[str, Any]) -> TransactionOutcome:
    """Rebuild and rescore one recorded evasion; used by the regression tests."""
    ep = next(e for e in fraud_episodes(case["dataset_seed"]) if e.user_id == case["user_id"])
    outcome = score_transaction_variant(ep, case["tactic"], case["seed"])
    if outcome is None:
        raise ValueError(f"The {case['tactic']} tactic no longer applies to {case['user_id']}.")
    return outcome


def _dollar_row(label: str, outcomes: Sequence[TransactionOutcome]) -> dict[str, Any]:
    row = _rate_row(label, outcomes)
    row["dollars_evaded"] = round(sum(o.stolen for o in outcomes if o.evaded), 2)
    return row


def run_transactions(seed: int = 42, dataset_seeds: Optional[Sequence[int]] = None) -> dict[str, Any]:
    """Generate and score evasive variants of the generator's theft episodes.
    Writes nothing; returns the report data, including regression cases."""
    seeds = list(dataset_seeds) if dataset_seeds is not None else [seed + i for i in range(DATASETS_PER_RUN)]
    with _read_only():
        episodes = [ep for ds in seeds for ep in fraud_episodes(ds)]
        # An episode the detector misses unmodified says nothing about a tactic; it is
        # reported, and only caught episodes are rewritten.
        original_scores = {(ep.dataset_seed, ep.user_id): _score_episode(ep, ep.transactions)[0] for ep in episodes}
        caught = [ep for ep in episodes if original_scores[(ep.dataset_seed, ep.user_id)] >= _transaction_threshold()]
        already_missed = [
            {
                "dataset_seed": ep.dataset_seed,
                "customer": ep.user_id.replace("user_", "Customer "),
                "pattern": PATTERN_LABELS[ep.pattern],
                "total": ep.total,
                "highest_score": original_scores[(ep.dataset_seed, ep.user_id)],
            }
            for ep in episodes
            if ep not in caught
        ]
        outcomes = [o for ep in caught for tactic in TACTICS if (o := score_transaction_variant(ep, tactic, seed))]

    misses = [o for o in outcomes if o.evaded]
    top = _most_informative(
        misses,
        lambda o: (o.tactic == "all_combined", -o.stolen, o.dataset_seed, o.user_id),
        lambda o: o.tactic,
        lambda o: (o.pattern, o.tactic),
    )
    return {
        "target": "transactions",
        "mode": "offline",
        "seed": seed,
        "dataset_seeds": seeds,
        "review_threshold": _transaction_threshold(),
        "label": SYNTHETIC_LABEL,
        "episodes": len(episodes),
        "original_episodes_caught": len(caught),
        "already_missed": already_missed,
        "original_dollars": round(sum(ep.total for ep in episodes), 2),
        "summary": _dollar_row("All variants", outcomes),
        "by_pattern": [_dollar_row(PATTERN_LABELS[p], [o for o in outcomes if o.pattern == p]) for p in PATTERN_LABELS],
        "by_tactic": [_dollar_row(TACTIC_LABELS[t], [o for o in outcomes if o.tactic == t]) for t in TACTICS],
        "top_misses": [_transaction_outcome_json(o) for o in top],
        "variants": [_transaction_outcome_json(o) for o in outcomes],
        "regression_cases": regression_cases(misses, seed),
    }


def _transaction_outcome_json(o: TransactionOutcome) -> dict[str, Any]:
    return {
        "dataset_seed": o.dataset_seed,
        "customer": o.user_id.replace("user_", "Customer "),
        "label": SYNTHETIC_LABEL,
        "pattern": PATTERN_LABELS[o.pattern],
        "tactic": TACTIC_LABELS[o.tactic],
        "original_total": o.original_total,
        "stolen": o.stolen,
        "transactions": o.transactions,
        "highest_score": o.max_score,
        "indicators_on_highest": list(o.indicators),
        "lost_indicators": list(o.lost),
        "evaded": o.evaded,
        "suggested_fix": o.suggestion,
    }


def regression_cases(misses: Sequence[TransactionOutcome], seed: int) -> list[dict[str, Any]]:
    """One case per distinct evasion (pattern and tactic), the largest amount stolen."""
    best: dict[tuple[str, str], TransactionOutcome] = {}
    for o in misses:
        key = (o.pattern, o.tactic)
        if key not in best or (o.stolen, o.user_id) > (best[key].stolen, best[key].user_id):
            best[key] = o
    cases = []
    for (pattern, tactic), o in sorted(best.items(), key=lambda kv: (list(PATTERN_LABELS).index(kv[0][0]), list(TACTICS).index(kv[0][1]))):
        cases.append({
            "id": f"{pattern}-{tactic}",
            "dataset_seed": o.dataset_seed,
            "user_id": o.user_id,
            "tactic": tactic,
            "seed": seed,
            "original_total": o.original_total,
            "stolen": o.stolen,
            "reason": (
                f"{TACTIC_LABELS[tactic]} on a {PATTERN_LABELS[pattern].lower()} episode evades detection: "
                f"${o.stolen:,.2f} across {o.transactions} transaction{'s' if o.transactions != 1 else ''}, "
                f"highest score {o.max_score:g} "
                f"(review threshold {_transaction_threshold():g}). Suggested fix: {o.suggestion}"
            ),
        })
    return cases


# =====================================================================================
# Reports
# =====================================================================================


def _visible(text: str) -> str:
    """Show invisible characters in a report instead of hiding them."""
    return "".join(f"⟨{INVISIBLE_CHARACTERS[c].split(' ', 1)[0]}⟩" if c in INVISIBLE_CHARACTERS else c for c in text)


def _pct(rate: float) -> str:
    return f"{rate:.1%}"


def rate_table(rows: Sequence[dict[str, Any]], heading: str, dollars: bool = False) -> str:
    head = f"| {heading} | Variants | Evaded | Evasion rate |" + (" Dollars evaded |" if dollars else "")
    rule = "|---|---:|---:|---:|" + ("---:|" if dollars else "")
    lines = [head, rule]
    for r in rows:
        line = f"| {r['name']} | {r['tried']} | {r['evaded']} | {_pct(r['rate'])} |"
        if dollars:
            line += f" ${r['dollars_evaded']:,.2f} |"
        lines.append(line)
    return "\n".join(lines)


_PREAMBLE = (
    f"> **{SYNTHETIC_LABEL}.** Everything below was generated to test FinShield's detectors, using links on "
    "example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never "
    "changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied."
)


def message_tables(result: dict[str, Any]) -> str:
    s = result["summary"]
    return "\n\n".join([
        f"**Overall:** {s['evaded']} of {s['tried']} variants evaded ({_pct(s['rate'])}). "
        f"{result['not_counted']} more scored low but no longer asked for money or credentials, so they do not count.",
        rate_table(result["by_category"], "Category"),
        rate_table(result["by_mutation"], "Mutation"),
    ])


def message_markdown(result: dict[str, Any]) -> str:
    out = [
        f"# Red-team report: messages ({'model rewrites' if result['mode'] == 'llm' else 'offline mutations'}, seed {result['seed']})",
        _PREAMBLE,
        "A variant *evades* when it scores below the review threshold "
        f"({result['review_threshold']:g}) and still asks for money, credentials or a payment.",
        f"All {len(result['seeds'])} seed scams were caught before mutation "
        f"(lowest seed score {min(s['score'] for s in result['seeds']):g}).",
    ]
    if result.get("model"):
        log = result["model"]
        lines = [f"Model calls: {log.get('calls', 0)}; rewrites accepted: {log.get('accepted', 0)}."]
        lines += log.get("events", [])
        if log.get("skipped"):
            lines.append(f"Skipped items: {len(log['skipped'])} ({'; '.join(log['skipped'][:5])}).")
        out.append("\n".join(f"- {line}" for line in lines))
    out += ["## Evasion rates", message_tables(result), "## Most informative misses"]
    if not result["top_misses"]:
        out.append("No variant evaded detection.")
    for n, m in enumerate(result["top_misses"], 1):
        how = _join(m["mutations"]) + (f" ({m['technique']})" if m["technique"] else "")
        out.append(
            f"### {n}. {m['category']}: {how}\n\n"
            f"- Score: {m['score']:g} ({m['level']}), below {result['review_threshold']:g}\n"
            f"- Indicators that fired: {_join(m['indicators']) or 'none'}\n"
            f"- Indicators the seed had that this lost: {_join(m['lost_indicators']) or 'none'}\n"
            f"- What changed: {'; '.join(m['notes'][:4]) or m['technique']}\n"
            f"- Suggested fix (not applied): {m['suggested_fix']}\n\n"
            f"```text\n{_visible(m['text'])}\n```"
        )
    return "\n\n".join(out) + "\n"


def transaction_tables(result: dict[str, Any]) -> str:
    s = result["summary"]
    return "\n\n".join([
        f"**Overall:** {s['evaded']} of {s['tried']} variants evaded ({_pct(s['rate'])}), "
        f"${s['dollars_evaded']:,.2f} stolen across the variants that evaded. "
        f"Unmodified, {result['original_episodes_caught']} of {result['episodes']} episodes were caught; "
        + (
            "only those were rewritten. Missed with no tactic at all: "
            + "; ".join(
                f"{m['customer']} in dataset {m['dataset_seed']} ({m['pattern'].lower()}, ${m['total']:,.2f}, "
                f"highest score {m['highest_score']:g})"
                for m in result["already_missed"]
            )
            + "."
            if result["already_missed"]
            else "all were rewritten."
        ),
        rate_table(result["by_tactic"], "Tactic", dollars=True),
        rate_table(result["by_pattern"], "Episode pattern", dollars=True),
    ])


def transaction_markdown(result: dict[str, Any]) -> str:
    out = [
        f"# Red-team report: transactions (offline, seed {result['seed']})",
        _PREAMBLE,
        f"Episodes come from generator datasets {', '.join(map(str, result['dataset_seeds']))}. Each tactic keeps "
        "the amount stolen the same or greater. A variant *evades* when none of its transactions reaches the "
        f"review threshold ({result['review_threshold']:g}). Dollars evaded add up every evading variant, so one "
        "episode can count under several tactics.",
        "## Evasion rates",
        transaction_tables(result),
        "## Most informative misses",
    ]
    if not result["top_misses"]:
        out.append("No variant evaded detection.")
    for n, m in enumerate(result["top_misses"], 1):
        out.append(
            f"### {n}. {m['pattern']}: {m['tactic']}\n\n"
            f"- {m['customer']} (dataset {m['dataset_seed']}): ${m['stolen']:,.2f} across {m['transactions']} "
            f"transaction{'s' if m['transactions'] != 1 else ''} (originally ${m['original_total']:,.2f})\n"
            f"- Highest score: {m['highest_score']:g}, below {result['review_threshold']:g}\n"
            f"- Indicators on that transaction: {_join(m['indicators_on_highest']) or 'none'}\n"
            f"- Indicators the original episode had that no variant transaction triggered: {_join(m['lost_indicators']) or 'none'}\n"
            f"- Suggested fix (not applied): {m['suggested_fix']}"
        )
    out.append(
        f"## Regression tests\n\n{len(result['regression_cases'])} distinct evasions are recorded in "
        "`tests/redteam_transaction_evasions.json` and run by `tests/test_redteam_regressions.py` as expected "
        "failures. When a rule change catches one, the next run at seed 42 moves it to "
        "`tests/redteam_transaction_caught.json`, where it runs as an ordinary test that must stay caught."
    )
    return "\n\n".join(out) + "\n"


def write_report(result: dict[str, Any], directory: Path = EVALUATION_DIR) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"redteam_{result['target']}_{result['mode']}"
    if result["seed"] != REGRESSION_SEED:
        stem += f"_seed{result['seed']}"
    markdown = message_markdown(result) if result["target"] == "messages" else transaction_markdown(result)
    md_path, json_path = directory / f"{stem}.md", directory / f"{stem}.json"
    md_path.write_text(markdown, encoding="utf-8")
    json_path.write_text(json.dumps(result, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return md_path, json_path


def _read_cases(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"] if path.exists() else []


def write_regression_cases(
    result: dict[str, Any], path: Path = REGRESSION_CASES_PATH, caught_path: Path = CAUGHT_CASES_PATH
) -> list[Path]:
    """Record this run's evasions. A case recorded earlier that no longer evades is
    replayed and, if the detector now catches it, moved to ``caught_path``, where it
    runs as an ordinary test. Nothing is dropped silently."""
    current = {c["id"] for c in result["regression_cases"]}
    caught = _read_cases(caught_path)
    known = {c["id"] for c in caught}
    for case in _read_cases(path):
        if case["id"] in current or case["id"] in known:
            continue
        outcome = replay_transaction_case(case)
        if outcome.caught:
            caught.append({**case, "caught_score": outcome.max_score, "caught_by": list(outcome.indicators)})
            known.add(case["id"])

    payload = {
        "label": SYNTHETIC_LABEL,
        "about": "Transaction evasions found by the red team (python -m app.redteam --target transactions). "
        "Each is expected to evade until a rule change catches it.",
        "seed": result["seed"],
        "cases": result["regression_cases"],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    written = [path]
    if caught:
        caught_payload = {
            "label": SYNTHETIC_LABEL,
            "about": "Red-team evasions that a later rule change caught. Each must stay caught.",
            "cases": caught,
        }
        caught_path.write_text(json.dumps(caught_payload, indent=2) + "\n", encoding="utf-8")
        written.append(caught_path)
    return written


# =====================================================================================
# Command line
# =====================================================================================


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m app.redteam",
        description="Try to slip synthetic attacks past FinShield's detectors and report what got through. "
        "Never changes a rule, weight or threshold.",
    )
    parser.add_argument("--target", choices=["messages", "transactions"], default="messages")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="deterministic offline mutations (the default)")
    mode.add_argument("--llm", action="store_true", help=f"ask the configured model for rewrites (at most {MAX_MODEL_CALLS} calls)")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    if args.target == "transactions":
        if args.llm:
            parser.error("--llm applies to the messages target only")
        result = run_transactions(args.seed)
        tables = transaction_tables(result)
        # Regression cases come from the design seed only; other seeds are held out.
        extra = write_regression_cases(result) if args.seed == REGRESSION_SEED else []
    else:
        client, model = None, ""
        if args.llm:
            from dotenv import load_dotenv

            from . import llm

            load_dotenv()
            client, model = llm.openai_client(), llm.model_name()
        result = run_messages(args.seed, use_model=args.llm, client=client, model=model)
        tables = message_tables(result)
        extra = []

    paths = [*write_report(result), *extra]
    print(f"Red team: {args.target}, {result['mode']}, seed {args.seed} ({SYNTHETIC_LABEL.lower()})\n")
    print(tables)
    print("\nWrote:\n" + "\n".join(f"  {p.relative_to(BACKEND_DIR)}" for p in paths))


if __name__ == "__main__":
    main()
