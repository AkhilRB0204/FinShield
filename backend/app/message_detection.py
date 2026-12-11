"""Deterministic rule-based risk scoring for messages.

Each rule takes the raw message text and the message rule registry, reads its
weight, phrases and thresholds from the registry, and returns a ``FraudFlag``
or ``None``. No numbers or phrases are defined here; see ``message_rules.py``.
Flags become a score in ``scoring.py``, exactly as transaction flags do.

Flag details are complete sentences quoting the phrase, address or domain that
triggered them, because the explanation layer repeats them verbatim. They must
never contain snake_case identifiers or state that a message is fraud.

The text is treated as data throughout: it is parsed with regular expressions,
never rendered or followed, and no link in it is fetched.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from email.utils import parseaddr
from functools import lru_cache
from itertools import groupby
from typing import Callable, Mapping, Optional
from urllib.parse import urlsplit

from .message_rules import HOMOGLYPHS, MESSAGE_RULES, REVIEW_THRESHOLD, TEXT_NORMALIZATION, ZERO_WIDTH_CHARACTERS
from .models import ExplanationSubject, FraudFlag, RiskAssessment, RiskLevel
from .rules import RuleConfig
from .scoring import assessment_from_flags
from .scoring import flag as _flag

Registry = Mapping[str, RuleConfig]
Rule = Callable[[str, Registry], Optional[FraudFlag]]


# --- Parsing ---------------------------------------------------------------------


@dataclass(frozen=True)
class Link:
    url: str
    host: str
    # The visible text of an HTML or Markdown link; None for a bare URL.
    text: Optional[str] = None


@dataclass(frozen=True)
class ParsedMessage:
    sender_name: str
    sender_address: str
    reply_to: str
    subject: str
    body: str
    links: tuple[Link, ...]
    # Words that had zero-width characters inside them, as they read once those are removed.
    zero_width_words: tuple[str, ...] = ()
    # Words that mixed Latin letters with look-alikes from another alphabet, as they read
    # once those are turned into the Latin letters they imitate.
    mixed_alphabet_words: tuple[str, ...] = ()

    @property
    def content(self) -> str:
        """What phrase rules read: the subject line and the body."""
        return f"{self.subject}\n{self.body}" if self.subject else self.body


_HEADER_RE = re.compile(r"^([A-Za-z][A-Za-z-]*):[ \t]*(.*)$")
# Only these open a header block. Any other "Word: text" line, such as
# "Urgent: please wire $5,000 today.", is content and must be screened.
_HEADER_NAMES = frozenset({"from", "reply-to", "to", "cc", "subject", "date", "sender"})
_ANCHOR_RE = re.compile(r"""<a\s[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_BARE_URL_RE = re.compile(r"""(?:https?://|www\.)[^\s<>"'()\[\]]+""", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
# Link text that reads as an address: "www.paypal.com", "https://paypal.com/login".
_ADDRESS_TEXT_RE = re.compile(r"^\s*(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:[/:?#]\S*)?\s*$", re.IGNORECASE)
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")

_ZERO_WIDTH_TABLE = {ord(c): None for c in ZERO_WIDTH_CHARACTERS}
_ZERO_WIDTH_CLASS = "[" + "".join(ZERO_WIDTH_CHARACTERS) + "]"
# A zero-width character between two Latin letters or digits breaks up a word. Elsewhere,
# such as between the parts of an emoji or in scripts that use them, it is ordinary.
_ZERO_WIDTH_IN_WORD_RE = re.compile(rf"[A-Za-z0-9]{_ZERO_WIDTH_CLASS}+[A-Za-z0-9]")
_HOMOGLYPH_TABLE = {ord(c): latin for c, latin in HOMOGLYPHS.items()}
_WORD_RE = re.compile(r"\w+")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _dedupe(items: list[str]) -> tuple[str, ...]:
    """Non-empty items in order of first appearance, ignoring case when comparing."""
    first: dict[str, str] = {}
    for item in items:
        if item:
            first.setdefault(item.lower(), item)
    return tuple(first.values())


def _zero_width_words(text: str) -> tuple[str, ...]:
    words = [
        re.sub(r"^\W+|\W+$", "", token.translate(_ZERO_WIDTH_TABLE))
        for token in text.split()
        if _ZERO_WIDTH_IN_WORD_RE.search(token)
    ]
    return _dedupe(words)


def _is_mixed(word: str) -> bool:
    return bool(_LATIN_RE.search(word)) and any(c in HOMOGLYPHS for c in word)


def _unmix(text: str) -> str:
    """Turn look-alike letters into Latin ones inside words that mix the two alphabets."""
    return _WORD_RE.sub(lambda m: m.group(0).translate(_HOMOGLYPH_TABLE) if _is_mixed(m.group(0)) else m.group(0), text)


def _host(url: str) -> str:
    target = url if re.match(r"^[a-z][a-z0-9+.-]*://", url, re.IGNORECASE) else f"http://{url}"
    try:
        host = (urlsplit(target).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    if "xn--" in host:
        # Internationalized names arrive encoded ("xn--pypal-4ve.com"); compare what they show.
        try:
            host = host.encode("ascii").decode("idna")
        except UnicodeError:
            pass
    return host


def _links(text: str) -> tuple[Link, ...]:
    links: list[Link] = []
    seen: set[tuple[str, Optional[str]]] = set()

    def add(url: str, label: Optional[str]) -> None:
        url = url.strip().rstrip(".,;:!?")
        host = _host(url)
        if host and (url, label) not in seen:
            seen.add((url, label))
            links.append(Link(url=url, host=host, text=label))

    covered: list[tuple[int, int]] = []
    for match in _ANCHOR_RE.finditer(text):
        add(match.group(1), " ".join(_TAG_RE.sub("", match.group(2)).split()) or None)
        covered.append(match.span())
    for match in _MARKDOWN_LINK_RE.finditer(text):
        add(match.group(2), match.group(1).strip() or None)
        covered.append(match.span())
    for match in _BARE_URL_RE.finditer(text):
        if not any(start <= match.start() < end for start, end in covered):
            add(match.group(0), None)
    return tuple(links)


@lru_cache(maxsize=64)
def parse_message(text: str) -> ParsedMessage:
    """Split leading email headers from the body.

    Only known header names count (From, Reply-To, To, Cc, Subject, Date and
    Sender, in any case). Headers are optional: the body starts at the first line
    that is not one of them, so text that opens with anything else is all body.

    Zero-width characters are removed first. Look-alike letters are then turned
    into Latin ones in the sender name, subject and body, but not in links or
    addresses, where the suspicious-link rule needs to see them as written.
    """
    zero_width_words = _zero_width_words(text)
    text = text.translate(_ZERO_WIDTH_TABLE)
    headers: dict[str, str] = {}
    lines = text.strip("\n").splitlines()
    i = 0
    while i < len(lines):
        match = _HEADER_RE.match(lines[i])
        if not match or match.group(1).lower() not in _HEADER_NAMES:
            break
        headers[match.group(1).lower()] = match.group(2).strip()
        i += 1
    if headers and i < len(lines) and lines[i].strip() == "":
        i += 1
    body = "\n".join(lines[i:]) if headers else text

    sender_name, sender_address = parseaddr(headers.get("from", ""))
    _, reply_to = parseaddr(headers.get("reply-to", ""))
    mixed = [m.group(0).translate(_HOMOGLYPH_TABLE) for m in _WORD_RE.finditer(text) if _is_mixed(m.group(0))]
    return ParsedMessage(
        sender_name=_unmix(sender_name.strip()),
        sender_address=sender_address.strip().lower(),
        reply_to=reply_to.strip().lower(),
        subject=_unmix(headers.get("subject", "")),
        body=_unmix(body),
        links=_links(text),
        zero_width_words=zero_width_words,
        mixed_alphabet_words=_dedupe(mixed),
    )


# --- Matching helpers ------------------------------------------------------------


_DIGIT_LETTERS = str.maketrans(TEXT_NORMALIZATION["digit_letters"])
_DIGIT_WORD_RE = re.compile("[A-Za-z" + re.escape("".join(TEXT_NORMALIZATION["digit_letters"])) + "]+")


def _undo_digit_letters(text: str) -> str:
    """``text`` with digits written for letters turned back ("g1ft" -> "gift"), in
    words that contain both. Character for character, so positions are unchanged."""
    def undo(m: re.Match[str]) -> str:
        word = m.group(0)
        return word.translate(_DIGIT_LETTERS) if _LATIN_RE.search(word) and not word.isalpha() else word

    return _DIGIT_WORD_RE.sub(undo, text)


def _letters_re(part: str) -> str:
    """One run of letters from a phrase word: doubled letters and, in long words, one
    separator between letters do not stop it matching."""
    n = TEXT_NORMALIZATION
    runs = [(char, len(list(group))) for char, group in groupby(part)]
    pieces = [re.escape(c) + (f"{{{k},}}" if n["repeated_letters"] else f"{{{k}}}") for c, k in runs]
    if len(part) < n["split_min_length"]:
        return "".join(pieces)
    separator = "(?:" + "|".join(re.escape(s) for s in n["split_separators"]) + ")?"
    return separator.join(pieces)


@lru_cache(maxsize=1024)
def _phrase_re(phrase: str) -> re.Pattern[str]:
    """A phrase's words in order, separated by whitespace. Within a word, letter runs
    follow ``_letters_re``; a hyphen also matches a space or nothing ("sign-in",
    "sign in", "signin"), and any other character must appear as written."""
    words = []
    for word in phrase.split():
        out = []
        for token in re.findall(r"[A-Za-z]+|-|[^A-Za-z-]", word):
            if token == "-":
                out.append(r"[-\s]?")
            elif token.isalpha():
                out.append(_letters_re(token))
            else:
                out.append(re.escape(token))
        words.append("".join(out))
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", re.IGNORECASE)


def _find(text: str, phrases: list[str]) -> list[str]:
    """The phrases present in ``text``, as they appear there, in order of first
    appearance and without repeats. Phrases contained in a longer match are dropped.

    Matching runs on ``text`` with digit-letters undone; what is quoted is the same
    stretch of ``text`` as written."""
    readable = _undo_digit_letters(text)
    hits: list[tuple[int, int, str]] = []
    for phrase in phrases:
        for match in _phrase_re(phrase).finditer(readable):
            hits.append((match.start(), match.end(), text[match.start():match.end()]))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    found: list[str] = []
    seen: set[str] = set()
    end = -1
    for start, stop, quoted in hits:
        if start < end:
            continue  # Inside a longer phrase already found.
        end = stop
        key = " ".join(quoted.lower().split())
        if key not in seen:
            seen.add(key)
            found.append(" ".join(quoted.split()))
    return found


def _join(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + f" and {items[-1]}"


def _quote_list(items: list[str]) -> str:
    return _join([f'"{item}"' for item in items])


def _domain(address: str) -> str:
    return address.rpartition("@")[2]


def _registrable(host: str) -> str:
    """Approximate registrable domain: the last two labels, or three under a
    two-letter country code with a generic second level ("example.co.uk")."""
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "gov", "ac"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _same_site(a: str, b: str) -> bool:
    return _registrable(a) == _registrable(b)


def _normalize(label: str, substitutions: Mapping[str, str]) -> str:
    label = label.lower()
    for imitation, letter in substitutions.items():
        label = label.replace(imitation, letter)
    return label


def _imitated_brand(host: str, p: Mapping) -> Optional[str]:
    """The brand ``host`` imitates, if any. A brand's own domain imitates nothing.

    A brand counts when it is a whole hyphen-separated part of the site name
    ("paypa1-secure.com") or a whole subdomain label ("paypal.com.verify.net"),
    after undoing character swaps and look-alike letters. Neighbouring parts are
    also read joined, so "e-zpass-pay.com" imitates "ezpass" and
    "wells-fargo-login.com" imitates "wellsfargo". Names that merely start with a
    brand ("microsoftonline.com", "amazonaws.com") are left alone.
    """
    registrable = _registrable(host)
    site = registrable.split(".")[0]
    if site in p["brands"]:
        return None
    subdomains = host[: -len(registrable)].rstrip(".").split(".") if host != registrable else []
    if p.get("read_hyphenated_subdomains"):
        # Hyphenated subdomain labels are read in parts too: "usps-redelivery.example.net".
        subdomains += [part for label in subdomains if "-" in label for part in label.split("-") if part]
    parts = [part for part in re.split(r"[-_]", site) if part]
    joined = ["".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 2, len(parts) + 1)]
    candidates = [*parts, *joined, *subdomains]
    normalized = {_normalize(label, p["substitutions"]) for label in candidates if label}
    for brand in p["brands"]:
        if brand in normalized:
            return brand
    return None


# --- Rules -----------------------------------------------------------------------


def rule_urgency(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["urgency"]
    p = cfg.params
    found = _find(parse_message(text).content, p["phrases"])
    if not found:
        return None
    severity = p["base_severity"] + p["severity_step"] * (len(found) - 1)
    return _flag(
        "urgency",
        cfg,
        severity,
        f"The message uses urgent, time-pressure language: {_quote_list(found)}.",
    )


def rule_sensitive_request(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["sensitive_request"]
    content = parse_message(text).content
    matched = [(kind, found) for kind in cfg.params["kinds"] if (found := _find(content, kind["phrases"]))]
    if not matched:
        return None
    severity = max(kind["severity"] for kind, _ in matched)
    parts = [f"{kind['name']} ({_quote_list(found)})" for kind, found in matched]
    asks = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + f" and {parts[-1]}"
    return _flag("sensitive_request", cfg, severity, f"The message mentions {asks}.")


def rule_suspicious_link(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["suspicious_link"]
    p = cfg.params
    severities = p["severities"]
    shorteners = {s.lower() for s in p["shorteners"]}

    findings: list[tuple[float, str]] = []
    for link in parse_message(text).links:
        if link.text:
            shown = _ADDRESS_TEXT_RE.match(link.text)
            if shown and not _same_site(shown.group(1).lower(), link.host):
                findings.append((
                    severities["mismatched_text"],
                    f'The link text "{link.text}" names a different address from the one it opens, "{link.host}".',
                ))
                continue
        if _IPV4_RE.match(link.host):
            findings.append((
                severities["raw_ip"],
                f'The link "{link.url}" points to a raw IP address, "{link.host}", rather than a named website.',
            ))
        elif link.host in shorteners or _registrable(link.host) in shorteners:
            findings.append((
                severities["shortener"],
                f'The link "{link.url}" uses the URL shortener "{link.host}", which hides where it leads.',
            ))
        elif (brand := _imitated_brand(link.host, p)) is not None:
            other_alphabet = (
                " It is written with look-alike letters from another alphabet."
                if any(ord(c) > 127 for c in link.host)
                else ""
            )
            findings.append((
                severities["lookalike_domain"],
                f'The link domain "{link.host}" imitates the name "{brand}" but is not its website.{other_alphabet}',
            ))

    if not findings:
        return None
    findings.sort(key=lambda f: f[0], reverse=True)  # Stable: equal severities keep message order.
    detail = " ".join(sentence for _, sentence in findings[: p["max_details"]])
    return _flag("suspicious_link", cfg, findings[0][0], detail)


def rule_sender_anomaly(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["sender_anomaly"]
    p = cfg.params
    message = parse_message(text)
    sender = message.sender_address
    if not sender:
        return None

    findings: list[tuple[float, str]] = []
    if message.reply_to and not _same_site(_domain(message.reply_to), _domain(sender)):
        findings.append((
            p["severities"]["reply_to_mismatch"],
            f'Replies go to "{message.reply_to}", on a different domain from the sender address "{sender}".',
        ))
    free_mail = {d.lower() for d in p["free_mail_domains"]}
    claimed = _find(message.sender_name, p["institutional_words"]) if message.sender_name else []
    if _domain(sender) in free_mail and claimed:
        findings.append((
            p["severities"]["free_mail_institution"],
            f'The sender name "{message.sender_name}" claims an institutional identity '
            f'({_quote_list(claimed)}), but the address "{sender}" is on the free email service '
            f'"{_domain(sender)}".',
        ))

    if not findings:
        return None
    return _flag(
        "sender_anomaly",
        cfg,
        max(severity for severity, _ in findings),
        " ".join(sentence for _, sentence in findings),
    )


def _is_pattern(entry: str) -> bool:
    """A group entry in braces ("{phone number}") names a pattern rather than a phrase."""
    return entry.startswith("{") and entry.endswith("}")


@lru_cache(maxsize=64)
def _pattern_re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def rule_scam_structure(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["scam_structure"]
    message = parse_message(text)
    content = message.content
    # Links that can stand in for a group: any link except to a listed brand's own site.
    outside_links = [
        link for link in message.links
        if _registrable(link.host).split(".")[0] not in cfg.params.get("brands", [])
    ]
    patterns = cfg.params.get("patterns", {})
    sentences = []
    for structure in cfg.params["structures"]:
        link_group = structure.get("link_satisfies_group")
        evidence: list[Optional[str]] = []
        for i, group in enumerate(structure["groups"]):
            found = _find(content, [entry for entry in group if not _is_pattern(entry)])
            if not found:
                found = [
                    m.group(0)
                    for entry in group
                    if _is_pattern(entry) and (m := _pattern_re(patterns[entry[1:-1]]).search(content))
                ][:1]
            if found:
                evidence.append(f'"{found[0]}"')
            elif i == link_group and outside_links:
                evidence.append(f'a link to "{outside_links[0].host}"')
            else:
                evidence.append(None)
        if all(evidence):
            sentences.append(f"The message follows the pattern of {structure['name']}, combining {_join(evidence)}.")
    if not sentences:
        return None
    return _flag("scam_structure", cfg, cfg.params["severity"], " ".join(sentences))


@lru_cache(maxsize=32)
def _crypto_payment_re(verbs: tuple[str, ...], connectors: tuple[str, ...], assets: tuple[str, ...], max_gap: int) -> re.Pattern[str]:
    def alternation(words: tuple[str, ...]) -> str:
        return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))

    amount = r"[$€£]?\d[\d,.]*"
    return re.compile(
        rf"(?<!\w)(?:{alternation(verbs)})(?:\s+(?:(?:{alternation(connectors)})(?!\w)|{amount})){{0,{max_gap}}}"
        rf"\s+(?:{alternation(assets)})(?!\w)",
        re.IGNORECASE,
    )


def _short_address(address: str) -> str:
    return address if len(address) <= 16 else f"{address[:8]}…{address[-6:]}"


def rule_crypto_request(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["crypto_request"]
    p = cfg.params
    severities = p["severities"]
    content = parse_message(text).content

    payment_re = _crypto_payment_re(tuple(p["verbs"]), tuple(p["connector_words"]), tuple(p["assets"]), p["max_gap"])
    requests = list(_dedupe([
        *_find(content, p["request_phrases"]),
        *(" ".join(m.group(0).split()) for m in payment_re.finditer(content)),
    ]))
    wallets = list(_dedupe([
        f'{wallet["name"]} ("{_short_address(m.group(0))}")'
        for wallet in p["wallet_patterns"]
        for m in re.finditer(wallet["pattern"], content)
    ]))
    promises = _find(content, p["promise_phrases"])

    findings: list[tuple[float, str]] = []
    if requests:
        findings.append((
            severities["payment_request"],
            f"The message asks for payment or verification in cryptocurrency: {_quote_list(requests)}.",
        ))
    if wallets:
        findings.append((severities["wallet_address"], f"The message includes {_join(wallets)}."))
    if promises:
        crypto_context = bool(requests or wallets or _find(content, p["assets"]))
        findings.append((
            severities["promise_with_crypto" if crypto_context else "promise_alone"],
            f"The message promises {_quote_list(promises)}"
            + (" in connection with cryptocurrency." if crypto_context else "."),
        ))
    if not findings:
        return None
    return _flag(
        "crypto_request",
        cfg,
        max(severity for severity, _ in findings),
        " ".join(sentence for _, sentence in findings),
    )


def rule_disguised_text(text: str, rules: Registry = MESSAGE_RULES) -> Optional[FraudFlag]:
    cfg = rules["disguised_text"]
    p = cfg.params
    message = parse_message(text)
    limit = p["max_details"]

    findings: list[tuple[float, str]] = []
    if message.zero_width_words:
        findings.append((
            p["severities"]["zero_width"],
            f"The message hides invisible characters inside {_quote_list(list(message.zero_width_words[:limit]))}, "
            "which can stop filters from recognizing those words.",
        ))
    if message.mixed_alphabet_words:
        findings.append((
            p["severities"]["mixed_alphabet"],
            f"The message writes {_quote_list(list(message.mixed_alphabet_words[:limit]))} with letters from "
            "another alphabet that look like Latin ones.",
        ))
    if not findings:
        return None
    return _flag(
        "disguised_text",
        cfg,
        max(severity for severity, _ in findings),
        " ".join(sentence for _, sentence in findings),
    )


RULE_FUNCTIONS: dict[str, Rule] = {
    "urgency": rule_urgency,
    "sensitive_request": rule_sensitive_request,
    "suspicious_link": rule_suspicious_link,
    "sender_anomaly": rule_sender_anomaly,
    "scam_structure": rule_scam_structure,
    "crypto_request": rule_crypto_request,
    "disguised_text": rule_disguised_text,
}


# --- Scoring ---------------------------------------------------------------------


def message_id(text: str) -> str:
    """A stable id for a message: the same text always gets the same id."""
    return "msg_" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def assess_message(text: str, rules: Registry = MESSAGE_RULES) -> RiskAssessment:
    """Score one message. Deterministic: the same text always scores the same."""
    flags = [
        flag
        for name, rule in RULE_FUNCTIONS.items()
        if name in rules and (flag := rule(text, rules)) is not None
    ]
    return assessment_from_flags(message_id(text), flags, rules)


# --- Explanation subject ---------------------------------------------------------

MESSAGE_ACTIONS: dict[RiskLevel, str] = {
    RiskLevel.LOW: "No action is needed; nothing in this message calls for extra caution.",
    RiskLevel.MEDIUM: "Treat this message with caution and confirm any request it makes through a channel you already trust.",
    RiskLevel.HIGH: "Do not act on this message until its sender is confirmed through a channel you already trust.",
    RiskLevel.CRITICAL: "Do not click its links, reply or send anything; report this message to your security team.",
}


def message_subject(text: str, review_threshold: float = REVIEW_THRESHOLD) -> ExplanationSubject:
    """How the explainer describes a message: its sender and subject line when it
    has them. The body is not passed; the flag details quote what matters."""
    message = parse_message(text)
    facts = []
    if message.sender_address:
        facts.append(("Sender", message.sender_address))
    if message.subject:
        facts.append(("Subject line", message.subject))
    return ExplanationSubject(
        noun="message",
        facts=facts,
        summary=f"This message from {message.sender_address}" if message.sender_address else "This message",
        review_threshold=review_threshold,
        actions=MESSAGE_ACTIONS,
    )
