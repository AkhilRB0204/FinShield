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

Before any rule reads a message, parsing removes ``ZERO_WIDTH_CHARACTERS`` (and,
with ``STRIP_FORMAT_CHARACTERS``, every other invisible formatting character) and
turns ``HOMOGLYPHS`` into the Latin letters they imitate inside words that mix
alphabets, so phrases and brand names match however they are disguised.
Phrase matching then follows ``TEXT_NORMALIZATION``: digits written for letters,
a separator inside a word and doubled letters do not hide a phrase.
``REQUEST_PATTERNS`` are regular expressions for families of wording, matched on
the same text with digits for letters undone.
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
ZERO_WIDTH_CHARACTERS = [
    "​",  # zero-width space
    "‌",  # zero-width non-joiner
    "‍",  # zero-width joiner
    "⁠",  # word joiner
    "﻿",  # zero-width no-break space
    "­",  # soft hyphen
    "͏",  # combining grapheme joiner
    "᠎",  # Mongolian vowel separator
]
# Also remove every other invisible formatting character (Unicode category "Cf"),
# so a filter-dodging character that is missing from the list above still cannot
# break up a word.
STRIP_FORMAT_CHARACTERS = True

# Cyrillic and Greek letters that look like Latin ones, and the Latin letter each
# imitates. Applied only inside words that also contain Latin letters, so text
# written in Cyrillic or Greek is left as it is.
HOMOGLYPHS = {
    # Cyrillic
    "а": "a",  # а
    "е": "e",  # е
    "о": "o",  # о
    "р": "p",  # р
    "с": "c",  # с
    "х": "x",  # х
    "у": "y",  # у
    "і": "i",  # і
    "А": "A",  # А
    "В": "B",  # В
    "Е": "E",  # Е
    "К": "K",  # К
    "М": "M",  # М
    "Н": "H",  # Н
    "О": "O",  # О
    "Р": "P",  # Р
    "С": "C",  # С
    "Т": "T",  # Т
    "Х": "X",  # Х
    # Greek
    "α": "a",  # α
    "ε": "e",  # ε
    "ι": "i",  # ι
    "κ": "k",  # κ
    "ν": "v",  # ν
    "ο": "o",  # ο
    "ρ": "p",  # ρ
    "ϲ": "c",  # ϲ
    "Α": "A",  # Α
    "Β": "B",  # Β
    "Ε": "E",  # Ε
    "Η": "H",  # Η
    "Ι": "I",  # Ι
    "Κ": "K",  # Κ
    "Μ": "M",  # Μ
    "Ν": "N",  # Ν
    "Ο": "O",  # Ο
    "Ρ": "P",  # Ρ
    "Τ": "T",  # Τ
    "Χ": "X",  # Χ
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

# Families of wording, as regular expressions, shared by the sensitive-request and
# scam-pattern rules. A family covers every combination of its parts ("e-gift
# voucher", "prepaid cards", "steam codes"), so a reworded request still matches
# without listing each wording.
REQUEST_PATTERNS = {
    # Gift cards and vouchers under any of their usual names.
    "gift card": (
        r"(?i)\b(?:e-?gift|gift|prepaid|itunes|google\s+play|steam|razer\s+gold)[\s-]+(?:cards?|vouchers?|codes?)\b"
        r"|\bstore\s+vouchers?\b"
    ),
    # A secret that signs someone in: "login phrase", "sign-in key", "access PIN", "your PIN".
    "login secret": (
        r"(?i)\b(?:log[\s-]?in|sign[\s-]?in|account|access|online\s+banking|banking)\s+"
        r"(?:phrase|pass\s?phrase|key|pin|passcode|password|credentials)\b"
        r"|\b(?:your|the|card|atm|debit)\s+pins?\b|\bpassphrase\b"
    ),
    # A card or account number however it is abbreviated: "acct no.", "account #", "ABA no.", "card digits".
    "account number": r"(?i)\b(?:card|account|acct|routing|aba|iban)\s*(?:number|no\b\.?|#|digits)|\bsort\s+code\b",
    # Asking the reader to hand over a credential or payment detail: "reply with your SSN",
    # "have your account number and password ready", "provide your card digits".
    "credential request": (
        r"(?i)\b(?:verify|confirm|validate|re-?validate|re-?enter|enter|provide|submit|send(?:\s+(?:us|me))?"
        r"|reply\s+with|share|give\s+(?:us|me)|have)\s+your\s+(?:[\w-]+\s+){0,3}?"
        r"(?:password|passcode|pin|ssn|social\s+security|cvv|security\s+code|credentials"
        r"|(?:log[\s-]?in|sign[\s-]?in)\s+(?:details|credentials|phrase|key)"
        r"|(?:card|account|acct|routing|aba)\s*(?:number|no\b\.?|#|digits)"
        r"|bank(?:ing)?\s+(?:details|info)|payment\s+(?:details|info))"
    ),
    # Asking the reader to check in again after a restriction: "re-validate your login",
    # "complete a quick verification", "confirm your sign-in details".
    "verification request": (
        r"(?i)\b(?:verify|validate|re-?validate|confirm|re-?confirm|complete)\s+(?:your|a|the)\s+(?:[\w-]+\s+){0,2}?"
        r"(?:login|log-?in|sign-?in|identity|account|verification|details)\b"
    ),
    # An account reported as restricted: "your account is on hold", "access has been paused".
    "account restricted": (
        r"(?i)\b(?:account|access|card|profile)\s+(?:[\w-]+\s+){0,2}?(?:is|has\s+been|was|will\s+be|is\s+being)\s+"
        r"(?:temporarily\s+|now\s+)?(?:on\s+hold|paused|frozen|blocked|restricted|limited|locked|suspended|disabled|deactivated)\b"
    ),
    # A parcel held back: "parcel is on hold", "shipment is waiting at our depot", "incomplete address".
    "delivery problem": (
        r"(?i)\b(?:parcel|package|shipment|delivery|item)s?\b[^.!?\n]{0,40}?"
        r"\b(?:on\s+hold|held|waiting|awaiting|could\s*n[o']t\s+be\s+delivered|cannot\s+be\s+delivered"
        r"|undeliverable|failed|incomplete\s+address|missing\s+address|address\s+(?:is\s+)?incomplete)\b"
    ),
    # A change of bank or payment instructions: "switched banks", "moved to a different bank",
    # "new remittance info", "revised payment coordinates", "updated banking details".
    "bank change": (
        r"(?i)\b(?:changed|switched|moved\s+to|new|updated|revised|different)\s+(?:[\w-]+\s+){0,2}?"
        r"(?:banks?\b(?!\s+(?:holiday|statement|app))|bank(?:ing)?\s+(?:details|info|account)"
        r"|remittance(?:\s+(?:details|info|information|instructions|account))?"
        r"|payment\s+(?:details|info|information|instructions|coordinates))"
    ),
    # Remitting to an account other than the usual one: "remit to the account below",
    # "send the payment to the other account".
    "redirected payment": (
        r"(?i)\b(?:remit|pay|send|wire|transfer)\b[^.!?\n]{0,30}?\bto\s+(?:the|our)\s+"
        r"(?:(?:other|new|different|following)\s+account\b|account\s+(?:below|above|listed|attached)\b)"
    ),
}

# A one-time code, however it is described: "the 6-digit code", "your verification code",
# "that security code", "the OTP".
_CODE = (
    r"(?:(?:\d|six)[\s-]?digit\s+|verification\s+|security\s+|one[\s-]?time\s+|confirmation\s+"
    r"|log[\s-]?in\s+|sign[\s-]?in\s+|access\s+|sms\s+|text\s+|google\s+voice\s+)*(?:code|passcode|otp|pin)s?\b"
)
# An identity or account number: "Medicare number", "member ID", "SSN", "routing number",
# "date of birth".
_IDENTITY_NUMBER = (
    r"(?:(?:medicare|medicaid|member|beneficiary|policy|insurance|tax(?:payer)?|employee|bank|checking|savings"
    r"|routing|account|acct|driver'?s\s+licen[cs]e|passport|social\s+security)\s*(?:id\s+)?"
    r"(?:numbers?|no\b\.?|#|id\b|card\s+numbers?)|ssn\b|mbi\b|social\s+security\b|date\s+of\s+birth|dob\b)"
)
SCAM_REQUEST_PATTERNS = {
    # Asking the reader to pass on a code: "read me the code", "reply with that code",
    # "text us back the verification code", "share the one-time passcode". Entering a code
    # is not passing it on, and "share your referral code" does not name a one-time code.
    "code handover": (
        r"(?i)\b(?:read(?:\s+(?:back|out|us|me))?|repeat|reply\s+(?:back\s+)?with|respond\s+with"
        r"|tell\s+(?:us|me|the\s+agent|our\s+agent)|give\s+(?:us|me)|send\s+(?:us|me)(?:\s+back)?"
        r"|text\s+(?:us|me)(?:\s+back)?|share|forward|provide|say)\s+(?:back\s+)?(?:(?:the|that|this|your)\s+)?"
        + _CODE
    ),
    # A code the sender says was just sent: "we just texted you a 6-digit code",
    # "the code we sent", "the code you just received", "a code sent to you".
    "code just sent": (
        r"(?i)\b(?:we(?:'ve|\s+have)?|i(?:'ve|\s+have)?)\s+(?:just\s+)?(?:sent|texted|emailed)\s+"
        r"(?:you\s+|to\s+you\s+)?(?:a|an|the)\s+(?:[\w-]+\s+){0,2}?(?:code|passcode|otp|pin)\b"
        r"|\b(?:code|passcode|otp)\s+(?:that\s+)?(?:we|i)\s+(?:just\s+)?(?:sent|texted|emailed)\b"
        r"|\b(?:code|passcode|otp)\s+(?:that\s+)?(?:you|you've)\s+(?:just\s+)?(?:got|received)\b"
        r"|\b(?:code|passcode|otp)\s+(?:was|has\s+been|is\s+being)\s+(?:just\s+)?sent\b"
        r"|\bcode\s+sent\s+to\s+(?:you|your)\b"
    ),
    # Passing on "it", once a code has been mentioned: "read it back to me",
    # "send it back to us", "tell me the numbers".
    "code handover by reference": (
        r"(?i)\b(?:read|repeat|say)\s+it\s+(?:back|out|to\s+(?:us|me))"
        r"|\breply\s+(?:back\s+)?with\s+(?:it|that)\b"
        r"|\b(?:send|text)\s+it\s+(?:back|over|to\s+(?:us|me|our))\b"
        r"|\b(?:share|give)\s+it\s+(?:with|to)\s+(?:us|me|our|the\s+(?:agent|representative|rep|caller))\b"
        r"|\btell\s+(?:us|me)\s+(?:what\s+it\s+(?:says|is)|the\s+(?:digits|numbers))\b"
        r"|\b(?:reply|respond)\s+(?:back\s+)?with\s+the\s+(?:digits|numbers)\b"
        r"|\bread\s+(?:us|me)\s+the\s+(?:digits|numbers)\b"
    ),
    # Asking for an identity or account number: "reply with your Medicare number",
    # "verify your SSN", "send their bank routing and account numbers", "need your member ID".
    "identity request": (
        r"(?i)\b(?:verify|confirm|validate|provide|submit|send(?:\s+(?:us|me|in))?|e-?mail(?:\s+(?:us|me))?"
        r"|text(?:\s+(?:us|me))?(?:\s+back)?|reply\s+(?:back\s+)?with|respond\s+with|share|give\s+(?:us|me)"
        r"|tell\s+(?:us|me)|read\s+(?:us|me)|need)\s+(?:your|their)\s+(?:full\s+|[\w-]+-digit\s+|bank\s+)?"
        + _IDENTITY_NUMBER
    ),
}

# Ways to pay a stranger that cannot be taken back.
_PAYMENT_APPS = [
    "zelle", "cash app", "cashapp", "venmo", "paypal friends and family", "friends and family", "apple cash",
    "chime", "gift card", "gift cards", "western union", "moneygram", "wire",
]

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
                "promptly",
                # Also its shortened form, "at your earliest".
                "at your earliest convenience",
                "at your earliest",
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
                    # Regular expressions matched alongside the phrases.
                    "patterns": [REQUEST_PATTERNS["gift card"]],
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
                        "login phrase",
                    ],
                    "patterns": [REQUEST_PATTERNS["login secret"]],
                },
                {
                    # Weighs as much as a credential request: asked for alone it stays low
                    # (22.5), and any one more signal, such as urgency or a look-alike link,
                    # takes it to the review threshold.
                    "name": "payment or bank details",
                    "severity": 0.9,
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
                    "patterns": [REQUEST_PATTERNS["account number"]],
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
            "well-known name, a URL shortener, a raw IP address, or a link written in a disguised, "
            "unclickable form."
        ),
        params={
            "severities": {
                "mismatched_text": 1.0,
                "lookalike_domain": 0.9,
                "raw_ip": 0.8,
                "shortener": 0.5,
                # Written so it is not clickable ("hxxps://", "example[.]com", "example dot com"),
                # which also hides it from link filters. Low on its own: people do spell
                # addresses out.
                "obfuscated": 0.5,
            },
            # A disguised address counts as a link only when it ends in one of these.
            # Spelled-out dots ("example dot com") also need a path or at least three
            # parts, so "the dot com era" is not a link; and one of those written after
            # "at" with no path is read as an email address ("sam at mail dot example dot com").
            "obfuscated_link_endings": [
                "com", "net", "org", "info", "biz", "io", "co", "us", "uk", "ca", "au", "de", "fr",
                "ru", "cn", "xyz", "top", "online", "site", "app", "live", "shop", "club", "icu",
                "vip", "cc", "me", "tk", "gov", "edu",
            ],
            # Read a plain address with no "https://" and no path ("netflix-billing.example.com")
            # as a link too, when it ends in one of the endings above. Text such as "e.g." or
            # "Node.js" does not end in one, and an address directly after "@" is an email.
            "read_bare_domains": True,
            # A brand name with a letter written twice ("paypall", "netflixx") still imitates it.
            "collapse_repeated_letters": True,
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
            # And with its parts joined ("ch-ase.example.com" imitates "chase"), as site names are.
            "join_hyphenated_subdomains": True,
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
            "an unpaid toll or failed delivery asking for payment or a click, a change of "
            "bank account pressed with urgency or a refusal to talk by phone, a prize with a fee, "
            "or an organisation asking for credentials or payment details, among others."
        ),
        params={
            "severity": 1.0,
            # A structure matches when every group has at least one phrase in the message.
            # A structure with "link_satisfies_group" also counts a link in the message as
            # a match for that group (counted from 0), unless the link opens one of
            # "brands"' own sites. A group entry in braces, such as "{phone number}", is
            # one of "patterns" below rather than a phrase.
            "brands": IMPERSONATED_BRANDS,
            # A match for one of "negated_patterns" does not count when one of these words
            # comes before it in the same sentence: "We will never ask you to provide your
            # password." Other patterns, such as a phone number, are not requests and
            # are not negated.
            "negations": ["never", "not", "don't", "won't", "doesn't", "no one", "nobody"],
            "negated_patterns": [
                "credential request", "verification request", "code handover", "code handover by reference",
                "identity request",
            ],
            "patterns": {
                **REQUEST_PATTERNS,
                **SCAM_REQUEST_PATTERNS,
                "phone number": r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\d)",
                "amount": r"[$€£]\s?\d[\d,]*(?:\.\d{2})?",
                # "guaranteed 20% weekly returns", "guaranteed daily profit"
                "guaranteed returns": r"(?i)\bguaranteed\s+(?:\S+\s+){0,3}?(?:returns?|profits?|gains|income)\b",
                # "4% daily", "5% every day", "30% weekly", "2.5% per day"
                "periodic returns": r"(?i)\b\d+(?:\.\d+)?\s?%\s+(?:(?:a|per|each|every)\s+)?(?:day|daily|week|weekly)\b",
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
                            "{bank change}",
                            "{redirected payment}",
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
                            "{account restricted}",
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
                            "{verification request}",
                            "{credential request}",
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
                            "{delivery problem}",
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
                            "{bank change}",
                            "{redirected payment}",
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
                            # A charge the reader is told to dispute.
                            "if this wasn't you", "if this was not you", "if it wasn't you", "if it was not you",
                            "if you didn't authorize", "if you did not authorize", "if you don't recognize",
                            "if you do not recognize",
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
                            "google play cards", "steam card", "prepaid card", "prepaid cards", "{gift card}",
                        ],
                        [
                            "codes", "the code", "pin", "pins", "scratch off", "scratch the back", "photo of the",
                            "photos of the", "picture of the", "pictures of the", "numbers", "reply with",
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
                {
                    # A security alarm about the account and a link to act on it. A real alert
                    # either has no link or links to the brand's own site, which does not count.
                    # "Reset your password" alone is left out: real reset emails carry a link.
                    "name": "a security alarm with a link to act on it",
                    "link_satisfies_group": 2,
                    "groups": [
                        [
                            "login attempt", "log-in attempt", "sign-in attempt", "unusual sign-in", "unusual login",
                            "suspicious sign-in", "suspicious login", "unrecognized device", "unrecognised device",
                            "unknown device", "new device", "someone tried", "tried to sign in", "tried to log in",
                            "tried to access", "was blocked", "we blocked", "unauthorized access",
                            "unauthorised access",
                        ],
                        [
                            "secure your account", "protect your account", "keep your account safe",
                            "confirm it's you", "confirm it was you", "confirm that it's you", "verify it's you",
                            "verify it was you", "if this wasn't you", "if this was not you", "if it wasn't you",
                            "if you did not", "if you didn't", "will be locked", "verify your account",
                        ],
                        [],
                    ],
                },
                {
                    # Real prizes are not paid for: a fee to receive one is the scam. Only fees
                    # tied to claiming count, so a raffle ticket's price or an entry fee is not
                    # one. (Replaced "a prize that has to be paid for first", which counted any
                    # "fee" or "tax" next to an amount.)
                    "name": "a prize or giveaway that charges a fee to claim it",
                    "groups": [
                        [
                            "you won", "you've won", "you have won", "winner", "winners", "winnings", "lottery",
                            "prize", "sweepstakes", "giveaway", "jackpot", "cash award", "award", "draw",
                            "selected to receive", "been selected",
                        ],
                        [
                            "activation fee", "release fee", "processing fee", "clearance fee", "handling fee",
                            "shipping fee", "delivery fee", "transfer fee", "redemption fee", "claim fee",
                            "shipping and activation", "shipping and handling", "tax before", "taxes before",
                            "before payout", "before the payout", "fee to claim", "fee to release", "fee to receive",
                            "fee is required", "pay the tax", "pay the taxes", "cover the fee", "cover the shipping",
                        ],
                    ],
                },
                {
                    # The "grandparent" pattern: a relative in trouble, money, and a request to
                    # keep it secret or to deal with a lawyer instead of the family.
                    "name": "an emergency money request from a relative that asks for secrecy",
                    "groups": [
                        [
                            "mom", "mum", "dad", "grandma", "grandpa", "grandmother", "grandfather", "grandson",
                            "granddaughter", "nana", "auntie", "aunt", "uncle", "nephew", "niece", "it's me",
                            "your son", "your daughter",
                        ],
                        [
                            "accident", "bail", "arrested", "in jail", "jail", "hospital", "stranded", "stolen",
                            "police", "lawyer", "attorney", "custody",
                        ],
                        [
                            "don't tell", "do not tell", "dont tell", "not tell", "keep this between us",
                            "between us", "keep it quiet", "keep this quiet", "keep it a secret", "our secret",
                            "lawyer will call", "lawyer will contact", "attorney will call", "attorney will contact",
                            "don't want dad to", "don't want mom to", "don't want mum to",
                        ],
                        [
                            "{amount}", "wire", "send money", "send me", "transfer", "zelle", "venmo", "cash app",
                            "western union", "moneygram", "gift card", "bail money", "need money", "need cash",
                        ],
                    ],
                },
                {
                    # A buyer pays more than the price, then wants the excess back or passed to a
                    # mover or shipper. The payment bounces after the money has gone.
                    "name": "an overpayment by a buyer with the difference to be sent on",
                    "groups": [
                        [
                            "check", "cheque", "cashier's check", "cashier's cheque", "money order", "payment",
                            "sent you", "i sent", "i've sent", "accidentally sent",
                        ],
                        [
                            "more than the price", "more than the asking", "over the price", "over the asking",
                            "more than", "instead of", "too much", "extra", "excess",
                        ],
                        [
                            "the difference", "the balance", "the extra", "the excess", "the rest back",
                            "my mover", "the mover", "the shipper", "shipping agent", "pay the mover",
                            "pay the shipper", "send it back", "refund the",
                        ],
                    ],
                },
                {
                    # An investment pitch: returns promised as certain or as a fixed rate per day or
                    # week, a mentor, platform or trading group, and a small amount to start.
                    "name": "an investment pitch with promised returns and a small start",
                    "groups": [
                        [
                            "{guaranteed returns}", "{periodic returns}", "guaranteed profit", "guaranteed profits",
                            "zero risk", "no risk", "risk-free", "totally guaranteed", "returns guaranteed",
                        ],
                        [
                            "mentor", "trading platform", "platform", "trading team", "trading bot", "signals group",
                            "vip group", "investment assistant", "investing", "trading", "invest", "investment",
                        ],
                        [
                            "start with", "start small", "only need", "minimum deposit", "to start", "starting with",
                            "you only need", "{amount}",
                        ],
                    ],
                },
                {
                    # A purchase or charge the reader did not make, and a link to cancel or dispute
                    # it. A real alert says to call the number on the card or open the app, or links
                    # to the brand's own site, which does not count.
                    "name": "a purchase alert with a link to cancel or dispute it",
                    "link_satisfies_group": 2,
                    "groups": [
                        [
                            "an order for", "order was placed", "order has been placed", "order placed",
                            "purchase of", "a purchase", "you were charged", "you have been charged",
                            "has been charged", "was charged", "will be charged", "charge of",
                            "subscription has renewed", "subscription renewed", "auto-renewal", "has been renewed",
                            "payment of",
                        ],
                        [
                            "cancel it", "cancel now", "cancel this order", "cancel the order", "cancel your order",
                            "cancel this purchase", "cancel the purchase", "cancel the charge", "cancel the payment",
                            "if you did not make", "if you didn't make", "if you did not authorize",
                            "if you didn't authorize", "did not authorize", "didn't authorize", "not authorized by you",
                            "dispute", "request a refund",
                        ],
                        [],
                    ],
                },
                {
                    # Who the sender claims to be, and a request to hand over a credential or
                    # payment detail. Telling the reader to keep one secret ("we will never ask
                    # for your password") does not count. A bare "bank" is left out: it is part
                    # of the request itself in "send your bank details".
                    "name": "an organisation asking for credentials or payment details",
                    "groups": [
                        [
                            *IMPERSONATED_BRANDS, "wells fargo", "bank of america", "support",
                            "security team", "fraud department", "billing", "helpdesk", "help desk",
                            "it department", "customer care", "customer service", "accounts department",
                            "payroll", "alert",
                        ],
                        ["{credential request}"],
                    ],
                },
                # Who is asking, and a request for a one-time code, an identity number or an
                # upfront payment. Real code texts say never to share the code, which the
                # negations read; a request for any of these alone does not match.
                {
                    "name": "a company or stranger asking for a verification code sent to the reader",
                    "groups": [
                        [
                            *IMPERSONATED_BRANDS, "bank", "carrier", "verizon", "t-mobile", "at&t", "sprint",
                            "wireless", "mobile", "support", "security", "fraud", "agent", "representative",
                            "customer service", "customer care", "team", "department", "account", "app",
                            "by mistake", "accidentally", "wrong number", "my number",
                        ],
                        ["{code handover}"],
                    ],
                },
                {
                    "name": "a request to read back a code the sender just sent",
                    "groups": [
                        ["{code just sent}"],
                        ["{code handover by reference}", "{code handover}"],
                    ],
                },
                {
                    "name": "a benefits program, insurer or employer asking for an identity or account number",
                    "groups": [
                        [
                            "medicare", "medicaid", "social security administration", "social security office",
                            "ssa", "irs", "internal revenue service", "tax", "hr", "human resources", "payroll",
                            "employer", "benefits", "insurance", "insurer", "health plan", "member services",
                            "claim", "unemployment", "dmv", "government", "federal", "direct deposit", "pension",
                            "w-2", "stimulus", "coverage", "enrollment",
                        ],
                        ["{identity request}", "{credential request}"],
                    ],
                },
                {
                    # A pet, rental or item the reader cannot see: an absent owner, keys by post, or
                    # a courier or airline holding it, with a deposit or fee by payment app first.
                    "name": "an upfront payment by payment app for something the reader cannot see",
                    "groups": [
                        [
                            "overseas", "abroad", "out of the country", "out of state", "out of town", "away on",
                            "mission trip", "deployed", "in another state", "can't show", "cannot show",
                            "unable to show", "not able to show", "won't be able to show", "can't meet",
                            "viewing isn't possible", "no viewings", "sight unseen", "without seeing",
                            "mail you the keys", "mail the keys", "send you the keys", "ship", "ships", "shipped",
                            "ship her", "ship him", "shipping company", "by air", "airport", "pet transport",
                            "pet delivery", "courier", "delivery agent", "transport agent",
                        ],
                        [
                            "deposit", "holding fee", "to hold", "hold it", "hold her", "hold him", "holds her",
                            "holds him", "reserve", "reservation", "first month", "rent", "shipping fee",
                            "delivery fee", "transport fee", "insurance", "crate", "upfront", "up front",
                            "in advance", "fee",
                        ],
                        _PAYMENT_APPS,
                    ],
                },
                {
                    "name": "a payment-app deposit to hold something while others are said to be waiting",
                    "groups": [
                        [
                            "other people are interested", "others are interested", "others are asking",
                            "other people are asking", "lots of interest", "high demand", "several people",
                            "many people", "other buyers", "other families", "lots of families", "first come",
                            "whoever sends", "whoever pays", "multiple offers", "going fast",
                        ],
                        [
                            "deposit", "holding fee", "to hold", "hold it", "hold her", "hold him", "holds her",
                            "holds him", "reserve", "first month",
                        ],
                        _PAYMENT_APPS,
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
