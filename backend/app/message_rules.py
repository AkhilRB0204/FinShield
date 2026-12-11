"""Message rule registry: every tunable number and word list in the message engine.

Same shape as ``rules.RULES``: rule name to a ``RuleConfig`` holding the rule's
weight, its display label, what it detects, and the parameters it reads.
``message_detection.py`` contains no numbers or phrases of its own. Everything
here is plain data (floats, strings, lists and dicts) so a tuning agent can read
and serialize it the same way as the transaction registry.

Scoring is shared with the transaction engine (``scoring.py``), so the compound
multiplier and the maximum score are the ones in ``rules.py``. Phrases are
matched case-insensitively as whole words; a space matches any run of
whitespace.

Before any rule reads a message, parsing removes ``ZERO_WIDTH_CHARACTERS`` and
turns ``HOMOGLYPHS`` into the Latin letters they imitate inside words that mix
the two alphabets, so phrases and brand names match however they are disguised.
Phrase matching then follows ``TEXT_NORMALIZATION``: digits written for letters,
a separator inside a word and doubled letters do not hide a phrase.
"""

from __future__ import annotations

from .rules import RuleConfig

# Scores at or above this are flagged for review.
REVIEW_THRESHOLD = 30

# Names that phishing domains and sender names imitate. Matched against domain
# labels, so very short names (which occur inside ordinary words) are left out.
IMPERSONATED_BRANDS = [
    "paypal",
    "apple",
    "microsoft",
    "amazon",
    "netflix",
    "google",
    "chase",
    "wellsfargo",
    "bankofamerica",
    "citibank",
    "docusign",
    "dropbox",
    "fedex",
    "coinbase",
    # Toll and postal services, the usual subjects of toll and delivery text scams.
    # "ups" is left out: as a whole domain part it also appears in "sign-ups" and "start-ups".
    "usps",
    "dhl",
    "royalmail",
    "ezpass",
    "sunpass",
    "fastrak",
]

# Invisible characters inserted to break up words ("pay​pal") so that filters
# miss them. Removed before matching; see the "disguised_text" rule.
ZERO_WIDTH_CHARACTERS = ["​", "‌", "‍", "⁠", "﻿"]

# Cyrillic letters that look like Latin ones, and the Latin letter each imitates.
# Applied only inside words that also contain Latin letters, so text written in
# Cyrillic is left as it is.
HOMOGLYPHS = {
    "а": "a",  # а
    "е": "e",  # е
    "о": "o",  # о
    "р": "p",  # р
    "с": "c",  # с
    "х": "x",  # х
    "у": "y",  # у
    "і": "i",  # і
    "А": "A",  # А
    "Е": "E",  # Е
    "О": "O",  # О
    "Р": "P",  # Р
    "С": "C",  # С
}

# How phrase matching sees through respelled keywords. Every phrase list in this
# registry is matched this way; the message is quoted as written, so a flag shows
# the disguised spelling ("g1ft c4rd"), not a cleaned-up one.
TEXT_NORMALIZATION = {
    # Digits and symbols standing in for letters ("g1ft", "p@yment"). Undone only in
    # words that also contain a letter, so "4471" and "$97" stay numbers.
    "digit_letters": {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a"},
    # A phrase word of at least this many letters still matches with one of
    # "split_separators" between any two of its letters ("rou-ting", "gi ft",
    # "pass.word"). Shorter words are left alone: split, they read as other words.
    "split_min_length": 4,
    "split_separators": [" ", "-", "."],
    # A letter written more than once ("baanking", "urrgent") still matches.
    "repeated_letters": True,
}

# The currencies the crypto rule recognizes.
_CRYPTO_ASSETS = ["bitcoin", "btc", "usdt", "tether", "ethereum", "eth", "crypto", "cryptocurrency"]

# The weights sum to 180.0, above the 100-point maximum, as in the transaction
# registry: a message tripping every rule saturates rather than landing short.
MESSAGE_RULES: dict[str, RuleConfig] = {
    "urgency": RuleConfig(
        weight=15.0,
        label="Urgent language",
        description="Language that pressures the reader to act quickly, such as deadlines and final warnings.",
        params={
            "phrases": [
                "urgent",
                "urgently",
                "immediately",
                "immediate action",
                "act now",
                "right away",
                "as soon as possible",
                "asap",
                "within 24 hours",
                "within 48 hours",
                "within the hour",
                "by end of day",
                "final notice",
                "final warning",
                "last chance",
                "expires today",
                "time-sensitive",
                "time sensitive",
                "do not delay",
                "don't delay",
                "failure to respond",
                "before it's too late",
                "last reminder",
                "final reminder",
                "straight away",
                "today",
                # Threats are pressure to act now.
                "arrest",
                "arrested",
                "warrant",
                "legal action",
                "disconnected",
                "permanently closed",
                "will be closed",
            ],
            # severity = min(1.0, base_severity + severity_step * (distinct phrases - 1))
            "base_severity": 0.5,
            "severity_step": 0.25,
        },
    ),
    "sensitive_request": RuleConfig(
        weight=25.0,
        label="Sensitive request",
        description="A request for login credentials, payment or bank details, or gift cards.",
        params={
            # Checked in order; the message's severity is the highest kind found.
            "kinds": [
                {
                    "name": "gift cards",
                    "severity": 1.0,
                    "phrases": [
                        "gift card",
                        "gift cards",
                        "itunes card",
                        "google play card",
                        "google play cards",
                        "steam card",
                        "card codes",
                        "scratch off the back",
                        # Common rewordings of the same request.
                        "prepaid card",
                        "prepaid cards",
                        "e-gift card",
                        "e-gift cards",
                        "store voucher",
                        "store vouchers",
                        "voucher code",
                        "voucher codes",
                    ],
                },
                {
                    "name": "login credentials",
                    "severity": 0.9,
                    "phrases": [
                        "password",
                        "passcode",
                        "login details",
                        "log in details",
                        "sign-in details",
                        "username and password",
                        "verify your account",
                        "verify your identity",
                        "confirm your identity",
                        "security code",
                        "verification code",
                        "one-time code",
                        "social security number",
                        # Common abbreviations and rewordings.
                        "ssn",
                        "cvv",
                        "pin number",
                        "one-time passcode",
                        "otp",
                        "login credentials",
                        "sign-in credentials",
                    ],
                },
                {
                    "name": "payment or bank details",
                    "severity": 0.6,
                    "phrases": [
                        "wire transfer",
                        "bank transfer",
                        "bank details",
                        "banking details",
                        "routing number",
                        "account number",
                        "card number",
                        "payment details",
                        "send payment",
                        "make a payment",
                        # Common abbreviations and rewordings.
                        "bank info",
                        "banking info",
                        "iban",
                        "aba number",
                        "acct number",
                        "acct no",
                        # A changed account is the scam-pattern rule's, which needs pressure
                        # alongside it. Cryptocurrency is the "crypto_request" rule's: a mention of
                        # Bitcoin is not a request for payment in it.
                    ],
                },
                {
                    # Ordinary between friends ("Venmo me $42"), so it counts for little on its
                    # own; the scam-pattern rule weighs it when a stranger or impostor asks.
                    "name": "payment by wire service or payment app",
                    "severity": 0.6,
                    "phrases": [
                        "zelle",
                        "venmo",
                        "cash app",
                        "western union",
                        "moneygram",
                    ],
                },
            ],
        },
    ),
    "suspicious_link": RuleConfig(
        weight=30.0,
        label="Suspicious link",
        description=(
            "A link whose text names a different address than it opens, a domain imitating a "
            "well-known name, a URL shortener, or a raw IP address."
        ),
        params={
            "severities": {
                "mismatched_text": 1.0,
                "lookalike_domain": 0.9,
                "raw_ip": 0.8,
                "shortener": 0.5,
            },
            "shorteners": [
                "bit.ly",
                "tinyurl.com",
                "t.co",
                "goo.gl",
                "ow.ly",
                "is.gd",
                "buff.ly",
                "rebrand.ly",
                "cutt.ly",
                "shorturl.at",
                "tiny.cc",
                "rb.gy",
            ],
            "brands": IMPERSONATED_BRANDS,
            # Character swaps used to imitate a name, undone before comparing. Domains are
            # lower-cased first, so only the lower-case look-alike letters can occur.
            "substitutions": {
                **{c: latin for c, latin in HOMOGLYPHS.items() if c.islower()},
                "0": "o",
                "1": "l",
                "3": "e",
                "5": "s",
                "rn": "m",
                "vv": "w",
            },
            # At most this many findings are described; the severity counts them all.
            "max_details": 3,
            # Read a brand name in a hyphenated subdomain label too ("usps-redelivery.example.net").
            "read_hyphenated_subdomains": True,
        },
    ),
    "sender_anomaly": RuleConfig(
        weight=20.0,
        label="Sender anomaly",
        description=(
            "A reply-to address on a different domain from the sender, or a free email address "
            "whose sender name claims to be an institution."
        ),
        params={
            "severities": {
                "reply_to_mismatch": 0.8,
                "free_mail_institution": 0.7,
            },
            "free_mail_domains": [
                "gmail.com",
                "googlemail.com",
                "yahoo.com",
                "outlook.com",
                "hotmail.com",
                "live.com",
                "aol.com",
                "icloud.com",
                "me.com",
                "proton.me",
                "protonmail.com",
                "gmx.com",
                "mail.com",
                "yandex.com",
                "zoho.com",
            ],
            # Words in a sender name that claim an institutional identity.
            "institutional_words": [
                "bank",
                "support",
                "security",
                "billing",
                "accounts",
                "payroll",
                "helpdesk",
                "help desk",
                "service",
                "services",
                "department",
                "administrator",
                "compliance",
                "fraud prevention",
                *IMPERSONATED_BRANDS,
            ],
        },
    ),
    "scam_structure": RuleConfig(
        weight=35.0,
        label="Known scam pattern",
        description=(
            "The structure of a known scam: an invoice with changed bank details, an executive "
            "asking for an urgent wire, an account-suspension notice asking the reader to act, "
            "an unpaid toll or failed delivery asking for payment or a click, or a change of "
            "bank account pressed with urgency or a refusal to talk by phone."
        ),
        params={
            "severity": 1.0,
            # A structure matches when every group has at least one phrase in the message.
            # A structure with "link_satisfies_group" also counts a link in the message as
            # a match for that group (counted from 0), unless the link opens one of
            # "brands"' own sites. A group entry in braces, such as "{phone number}", is
            # one of "patterns" below rather than a phrase.
            "brands": IMPERSONATED_BRANDS,
            "patterns": {
                "phone number": r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\d)",
                "amount": r"[$€£]\s?\d[\d,]*(?:\.\d{2})?",
                # "guaranteed 20% weekly returns", "guaranteed daily profit"
                "guaranteed returns": r"(?i)\bguaranteed\s+(?:\S+\s+){0,3}?(?:returns?|profits?|gains|income)\b",
            },
            "structures": [
                {
                    "name": "an invoice redirect",
                    "groups": [
                        ["invoice", "invoices", "outstanding payment", "remittance", "amount due"],
                        [
                            "new bank details",
                            "new banking details",
                            "updated bank details",
                            "updated banking details",
                            "changed our bank",
                            "new account details",
                            "new account number",
                            "update your records",
                            "update the payment details",
                        ],
                    ],
                },
                {
                    "name": "an executive wire request",
                    "groups": [
                        ["wire transfer", "wire the", "wire funds", "bank transfer", "transfer the funds"],
                        [
                            "ceo",
                            "cfo",
                            "chief executive",
                            "president",
                            "keep this confidential",
                            "keep this between us",
                            "i'm in a meeting",
                            "i am in a meeting",
                            "don't call",
                            "do not call",
                        ],
                    ],
                },
                {
                    "name": "an account-suspension notice",
                    "groups": [
                        [
                            "suspended",
                            "will be suspended",
                            "has been locked",
                            "has been limited",
                            "has been disabled",
                            "deactivated",
                            "unusual activity",
                            "unusual sign-in activity",
                            "has been restricted",
                            "temporarily restricted",
                            "suspicious activity",
                            "suspicious login",
                            "irregular login",
                        ],
                        [
                            "verify your account",
                            "confirm your identity",
                            "verify your identity",
                            "restore access",
                            "reactivate",
                            "click the link",
                            "click here",
                            "log in to",
                            "sign in to",
                            "unlock your account",
                            "validate your account",
                        ],
                    ],
                },
                {
                    "name": "a toll or delivery payment demand",
                    "link_satisfies_group": 1,
                    "groups": [
                        [
                            "unpaid toll",
                            "unpaid tolls",
                            "outstanding toll",
                            "outstanding tolls",
                            "toll balance",
                            "toll violation",
                            "toll charges",
                            "e-zpass",
                            "ezpass",
                            "sunpass",
                            "fastrak",
                            "package could not be delivered",
                            "parcel could not be delivered",
                            "shipment could not be delivered",
                            "unable to deliver your package",
                            "delivery attempt failed",
                            "redelivery fee",
                            "redelivery charge",
                        ],
                        [
                            "pay now",
                            "pay the",
                            "pay your",
                            "pay a",
                            "pay online",
                            "make a payment",
                            "submit payment",
                            "complete payment",
                            "payment required",
                            "payment is required",
                            "settle",
                            "late fee",
                            "late fees",
                            "penalty",
                            "redelivery fee",
                            "redelivery charge",
                            "card number",
                            "card details",
                        ],
                    ],
                },
                {
                    "name": "a change of bank account under pressure",
                    "groups": [
                        [
                            "changed our bank",
                            "changed our banking",
                            "new bank account",
                            "new bank details",
                            "new banking details",
                            "updated bank details",
                            "updated banking details",
                            "updated bank account",
                            "new account for payment",
                            "new account for payments",
                            "wire to the new account",
                            "transfer to the new account",
                            "pay into the new account",
                            "bank details have changed",
                            "banking details have changed",
                            "bank account has changed",
                        ],
                        [
                            "don't call",
                            "do not call",
                            "email only",
                            "only by email",
                            "only via email",
                            "can't take calls",
                            "cannot take calls",
                            "unable to take calls",
                            "keep this confidential",
                            "urgent",
                            "urgently",
                            "immediately",
                            "asap",
                            "as soon as possible",
                            "right away",
                            "by end of day",
                        ],
                    ],
                },
                # Shapes of common scams: who the sender claims to be, and what they ask
                # for. Each needs both, so a claim or a request alone never matches.
                {
                    "name": "a relative writing from a new number and asking for money",
                    "groups": [
                        [
                            "new number", "my new number", "new phone", "temporary number", "friend's phone",
                            "new whatsapp", "different number", "lost my phone", "dropped my phone",
                            "broke my phone", "phone broke", "phone got stolen", "phone was stolen", "phone fell",
                        ],
                        [
                            "pay a bill", "pay my", "pay an", "pay for", "pay the", "help me pay", "a payment",
                            "send money", "send me", "send it", "transfer", "to this account", "bail", "lend me",
                            "borrow", "cash app", "venmo", "zelle", "western union", "{amount}",
                        ],
                    ],
                },
                {
                    "name": "a request to move money to a safe account",
                    "groups": [
                        [
                            "safe account", "secure account", "protected account", "holding account", "safe wallet",
                            "government-protected account", "to protect your money", "to protect your funds",
                            "to protect your assets", "to protect your savings", "keep it safe",
                            "keep your money safe",
                        ],
                        ["move", "transfer", "send", "wire", "withdraw", "deposit"],
                    ],
                },
                {
                    "name": "an alarming alert that asks for a call to a number it supplies",
                    "groups": [
                        [
                            "virus", "trojan", "malware", "infected", "hacked", "breached", "compromised",
                            "suspicious activity", "unauthorized", "has been charged", "will be charged", "renewal",
                            "subscription", "you have sent", "you sent", "tried to buy", "security alert",
                        ],
                        ["call", "contact", "helpline", "hotline", "speak to", "press 1"],
                        # A real bank alert says "call the number on the back of your card";
                        # this pattern needs the message itself to supply the number.
                        ["{phone number}"],
                    ],
                },
                {
                    "name": "a tax office, agency or official demanding payment or details",
                    "link_satisfies_group": 1,
                    "groups": [
                        [
                            "irs", "internal revenue service", "hmrc", "social security administration",
                            "tax office", "department of revenue", "sheriff", "police department", "officer",
                            "federal agent", "security team", "investigations unit", "government",
                        ],
                        [
                            "pay now", "payment must be made", "pay the", "pay your", "settle",
                            "verify your bank details", "confirm your card", "bank details", "card details",
                            "call", "press 1",
                        ],
                    ],
                },
                {
                    "name": "a threat of arrest, disconnection or closure with a demand",
                    "link_satisfies_group": 1,
                    "groups": [
                        [
                            "arrest", "arrested", "warrant", "legal action", "lawsuit", "prosecution", "seized",
                            "disconnected", "disconnection", "permanently closed", "will be closed",
                            "suspension of your", "suspended",
                        ],
                        ["pay", "settle", "fine", "call", "press 1", "confirm your", "verify your", "send"],
                    ],
                },
                {
                    "name": "a refund or overpayment that has to be sent back or verified",
                    "groups": [
                        [
                            "refund", "refunded", "accidentally sent", "sent you by mistake", "by mistake",
                            "wrong number", "wrong account", "sent to the wrong", "paid twice", "overpaid",
                            "overpayment", "more than the price", "in error",
                        ],
                        [
                            "send it back", "send back", "return the", "refund the extra", "send the difference",
                            "verify your account", "confirm your identity", "card number", "to receive it",
                            "to release it", "claim",
                        ],
                    ],
                },
                {
                    "name": "a job offer that asks for a payment first",
                    "groups": [
                        [
                            "job", "task", "tasks", "work from home", "from home", "hiring", "recruiting",
                            "recruiter", "commission", "mystery shopper", "mystery shoppers", "per task",
                            "part-time work", "your earnings",
                        ],
                        [
                            "deposit", "top up", "recharge", "equipment fee", "training fee", "fee",
                            "activate your", "unlock your earnings", "send the rest", "pay the",
                        ],
                    ],
                },
                {
                    "name": "a romantic or emergency plea for money by an untraceable method",
                    "link_satisfies_group": 1,
                    "groups": [
                        [
                            "my love", "honey", "darling", "sweetheart", "babe", "dating app", "hospital",
                            "stranded", "customs", "bail", "car accident", "police station", "cards were stolen",
                        ],
                        [
                            "western union", "moneygram", "wire it", "wire the money", "gift card", "gift cards",
                            "bitcoin", "customs fee", "delivery tax", "clearance fee", "send it", "send cash",
                        ],
                    ],
                },
                {
                    "name": "a request to buy gift cards and pass on their codes",
                    "groups": [
                        [
                            "gift card", "gift cards", "itunes card", "itunes cards", "google play card",
                            "google play cards", "steam card", "prepaid card", "prepaid cards",
                        ],
                        [
                            "codes", "the code", "pin", "pins", "scratch off", "scratch the back", "photo of the",
                            "photos of the", "picture of the", "pictures of the",
                        ],
                    ],
                },
                {
                    "name": "an investment promising guaranteed returns in cryptocurrency",
                    "groups": [
                        ["{guaranteed returns}"],
                        ["usdt", "bitcoin", "btc", "crypto", "ethereum", "eth", "trading desk", "trading platform"],
                    ],
                },
                {
                    "name": "a prize or stranger asking to be paid by an untraceable method",
                    "groups": [
                        [
                            "you won", "you've won", "you have won", "winner", "lottery", "prize", "sweepstakes",
                            "buyer", "business account", "processing fee", "release fee", "changed banks",
                            "instead of the usual",
                        ],
                        [
                            "zelle", "venmo", "cash app", "western union", "moneygram", "gift card", "gift cards",
                            "usdt", "bitcoin", "crypto", "wire",
                        ],
                    ],
                },
            ],
        },
    ),
    "crypto_request": RuleConfig(
        weight=35.0,
        label="Cryptocurrency request",
        description=(
            "A request to pay or verify with cryptocurrency, a crypto ATM or a wallet address, "
            "or a promise of guaranteed or doubled returns."
        ),
        params={
            "severities": {
                "payment_request": 1.0,
                "wallet_address": 1.0,
                # A returns promise counts fully only alongside a cryptocurrency mention;
                # alone it may be an ordinary savings advertisement.
                "promise_with_crypto": 1.0,
                "promise_alone": 0.6,
            },
            "assets": _CRYPTO_ASSETS,
            # A payment request is one of these verbs followed, within "max_gap" words
            # that are all "connector_words" or amounts ("$500", "0.05"), by an asset:
            # "pay the fee in bitcoin", "send 0.05 BTC", "verify your account with USDT".
            "verbs": ["send", "pay", "deposit", "transfer", "verify"],
            "connector_words": [
                "the", "this", "that", "a", "an", "your", "my", "me", "us", "it", "them",
                "fee", "fine", "amount", "balance", "payment", "deposit", "small",
                "account", "identity", "wallet",
                "in", "with", "via", "using", "through", "as", "of", "worth",
                "usd", "dollars",
            ],
            "max_gap": 5,
            # Requests that need no verb.
            "request_phrases": [
                "crypto atm",
                "bitcoin atm",
                "btc atm",
                "cryptocurrency atm",
                "coin atm",
                "verify your wallet",
                "validate your wallet",
                "connect your wallet",
                "sync your wallet",
                "wallet verification",
                "to this wallet",
                "to the wallet address",
                "to the following wallet",
                "wallet address below",
                "bitcoin kiosk",
                "crypto kiosk",
            ],
            # Regular expressions, matched case-sensitively (Bitcoin's legacy format is).
            "wallet_patterns": [
                {"name": "a Bitcoin wallet address", "pattern": r"\bbc1[ac-hj-np-z02-9]{39,59}\b"},
                {"name": "a Bitcoin wallet address", "pattern": r"\b[13][a-km-zA-HJ-NP-Z1-9]{25,34}\b"},
                {"name": "an Ethereum wallet address", "pattern": r"\b0x[0-9a-fA-F]{40}\b"},
            ],
            "promise_phrases": [
                "guaranteed returns",
                "guaranteed return",
                "guaranteed profit",
                "guaranteed profits",
                "guaranteed daily profit",
                "risk-free returns",
                "risk-free profit",
                "double your crypto",
                "double your bitcoin",
                "double your money",
                "double your investment",
                "triple your investment",
            ],
        },
    ),
    "disguised_text": RuleConfig(
        weight=20.0,
        label="Disguised text",
        description=(
            "Invisible characters inside words, or words that mix in look-alike letters from "
            "another alphabet, which are used to slip words past filters."
        ),
        params={
            "severities": {
                "zero_width": 1.0,
                "mixed_alphabet": 1.0,
            },
            # At most this many disguised words are quoted.
            "max_details": 3,
        },
    ),
}
