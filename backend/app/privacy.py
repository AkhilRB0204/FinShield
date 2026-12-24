"""Personal details taken out of text before it reaches a language model.

Visitors can type anything into Analyze, Screen or Ask, including real card
numbers, account numbers, SSNs, emails, phone numbers and addresses. Scoring
always runs on the original text, so no score changes; only the copy sent to the
model is redacted. Placeholders use parentheses, never square brackets, which the
analyst's citation check reads as references.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Callable

CARD = "(card number removed)"
ACCOUNT = "(account number removed)"
ROUTING = "(routing number removed)"
SSN = "(SSN removed)"
EMAIL = "(email address removed)"
PHONE = "(phone number removed)"
ADDRESS = "(street address removed)"


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


# 13 to 19 digits, optionally grouped by single spaces or hyphens.
_CARD_RE = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-]|\.\d)")
_SSN_RE = re.compile(r"(?<![\w.-])(?!000|666|9\d\d)\d{3}([- ])(?!00)\d{2}\1(?!0000)\d{4}(?![\w-]|\.\d)")
_ROUTING_RE = re.compile(
    r"\b(?P<label>routing|aba|rtn)(?P<sep>(?:\s+(?:transit\s+)?(?:number|no\.?|#))?\s*[:#]?\s*)(?P<number>\d{9})\b",
    re.IGNORECASE,
)
_ACCOUNT_RE = re.compile(
    r"\b(?P<label>account|acct\.?|a/c)(?P<sep>(?:\s+(?:number|no\.?|#))?\s*[:#]?\s*)(?P<number>\d(?:[ -]?\d){5,16})(?![\w-])",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
# North American numbers with separators: 202-555-0101, (202) 555-0101, +1 202 555 0101.
_PHONE_RE = re.compile(r"(?<![\w.-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-]|\.\d)")
_STREET_SUFFIX = (
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Way|Court|Ct|Place|Pl|"
    r"Terrace|Ter|Circle|Cir|Parkway|Pkwy|Highway|Hwy)"
)
_ADDRESS_RE = re.compile(
    rf"\b\d{{1,6}}\s+(?:[NSEW]\.?\s+)?(?:[A-Z][A-Za-z'-]*\s+){{1,3}}{_STREET_SUFFIX}\b\.?(?:\s+(?:[NS][EW]|[NSEW])\b\.?)?"
    r"(?:,?\s+(?:Apt|Apartment|Suite|Ste|Unit)\.?\s*#?\s*\w+|,?\s+#\s*\w+)?"
)


def _cards(text: str, found: set[str]) -> str:
    def replace(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            found.add("card")
            return CARD
        return m.group(0)

    return _CARD_RE.sub(replace, text)


def _sub(pattern: re.Pattern[str], placeholder: str | Callable[[re.Match[str]], str], kind: str, text: str, found: set[str]) -> str:
    def replace(m: re.Match[str]) -> str:
        found.add(kind)
        return placeholder(m) if callable(placeholder) else placeholder

    return pattern.sub(replace, text)


def redact(text: str) -> tuple[str, set[str]]:
    """``text`` with personal details replaced by placeholders, and the kinds
    found ("card", "ssn", "routing", "account", "email", "phone", "address")."""
    if not text:
        return text, set()
    found: set[str] = set()
    out = _cards(text, found)
    out = _sub(_SSN_RE, SSN, "ssn", out, found)
    out = _sub(_ROUTING_RE, lambda m: f"{m.group('label')}{m.group('sep')}{ROUTING}", "routing", out, found)
    out = _sub(_ACCOUNT_RE, lambda m: f"{m.group('label')}{m.group('sep')}{ACCOUNT}", "account", out, found)
    out = _sub(_EMAIL_RE, EMAIL, "email", out, found)
    out = _sub(_PHONE_RE, PHONE, "phone", out, found)
    out = _sub(_ADDRESS_RE, ADDRESS, "address", out, found)
    return out, found


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """A copy of chat ``messages`` with every text content redacted, and whether
    anything was. Tool calls and ids are left as they are."""
    hidden = False
    out = copy.deepcopy(messages)
    for message in out:
        content = message.get("content")
        if isinstance(content, str):
            message["content"], found = redact(content)
            hidden = hidden or bool(found)
    return out, hidden
