"""API keys for the endpoints that write or can reach a language model.

Keys come from the environment, never from code or files:

- ``API_KEYS``: comma-separated full keys, for trusted clients.
- ``DEMO_API_KEYS``: comma-separated demo keys, for public clients. What one
  buys is a separate, lower rate limit (``DEMO_PER_MINUTE``,
  ``DEMO_PER_DAY``, ``DEMO_PER_VISITOR_DAY``) and the ability to rotate it without touching full keys.

- ``PROXY_API_KEYS``: comma-separated keys for the site's server-side proxy
  (``frontend/api/proxy.js``). Each is a demo key that may also vouch for
  the visitor's address in ``X-FinShield-Visitor-IP`` (``VISITOR_HEADER``),
  so per-visitor limits see the visitor, not the proxy's address. The
  header is believed only on a request carrying one of these keys, and only
  when it holds a valid IP address; on any other request it is ignored.

A client sends its key in the ``X-API-Key`` header. The server keeps only
SHA-256 digests of the configured keys, and checks a presented key against
every one of them with ``hmac.compare_digest``. Hashing first makes every
comparison the same length, and checking all of them means the time taken does
not depend on which key matched, how far a guess got, or whether it matched.

With no keys configured, protected endpoints refuse every request (503): a
deployment that forgot its keys fails closed, not open. Keys are never logged
or echoed; only their number is.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from dataclasses import dataclass
from typing import Literal, Mapping, Optional

from . import limits

logger = logging.getLogger("uvicorn.error")

HEADER = "X-API-Key"
VISITOR_HEADER = "X-FinShield-Visitor-IP"
# Longer than any key FinShield issues; a longer header is refused unread.
MAX_KEY_LENGTH = 256
# Configured keys shorter than this are refused at startup: too easy to guess.
MIN_KEY_LENGTH = 16

Tier = Literal["full", "demo"]

# The routes that need a key, by method and path. Every route that is not a GET
# must be listed (a test checks it); GET routes are public and read-only.
PROTECTED: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("POST", re.compile(r"/analyze")),
    ("POST", re.compile(r"/analyze-message")),
    ("POST", re.compile(r"/ask")),
    ("POST", re.compile(r"/ask/chat")),
    ("POST", re.compile(r"/transactions/[^/]+/review")),
    ("POST", re.compile(r"/cases/[^/]+/summary")),
    ("POST", re.compile(r"/cases/[^/]+/close")),
    ("POST", re.compile(r"/confirmations/[^/]+/answer")),
    # A GET, but it hands out the tokens that answer confirmations.
    ("GET", re.compile(r"/customers/[^/]+/inbox")),
)


def is_protected(method: str, path: str) -> bool:
    return any(method == m and pattern.fullmatch(path) for m, pattern in PROTECTED)


def _digest(key: str) -> bytes:
    return hashlib.sha256(key.encode("utf-8")).digest()


def _parse(raw: Optional[str], name: str) -> list[str]:
    keys = [k.strip() for k in (raw or "").split(",") if k.strip()]
    short = [k for k in keys if len(k) < MIN_KEY_LENGTH]
    if short:
        # The count only: a key is never logged, not even a short one.
        logger.error("%d key(s) in %s are shorter than %d characters and are ignored.", len(short), name, MIN_KEY_LENGTH)
    return [k for k in keys if len(k) >= MIN_KEY_LENGTH]


@dataclass(frozen=True)
class Keyring:
    """Digests of the configured keys, each with its tier."""

    entries: tuple[tuple[bytes, Tier], ...]
    # Digests of the proxy's keys: demo keys that may vouch for a visitor's address.
    proxies: tuple[bytes, ...] = ()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Keyring":
        full = _parse(environ.get("API_KEYS"), "API_KEYS")
        demo = _parse(environ.get("DEMO_API_KEYS"), "DEMO_API_KEYS")
        proxy = _parse(environ.get("PROXY_API_KEYS"), "PROXY_API_KEYS")
        return cls(
            tuple((_digest(k), "full") for k in full) + tuple((_digest(k), "demo") for k in demo + proxy),
            tuple(_digest(k) for k in proxy),
        )

    @property
    def configured(self) -> bool:
        return bool(self.entries)

    def counts(self) -> dict[Tier, int]:
        return {"full": sum(t == "full" for _, t in self.entries), "demo": sum(t == "demo" for _, t in self.entries)}

    def is_proxy(self, presented: Optional[str]) -> bool:
        """Whether ``presented`` is one of the proxy's keys, compared like ``tier``."""
        if not presented or len(presented) > MAX_KEY_LENGTH:
            return False
        candidate = _digest(presented)
        found = False
        for digest in self.proxies:
            found = hmac.compare_digest(candidate, digest) or found
        return found

    def tier(self, presented: Optional[str]) -> Optional[Tier]:
        """The tier of ``presented``, or ``None`` when it matches no key.

        Every configured key is compared, with no early exit, using
        ``hmac.compare_digest`` on equal-length digests."""
        if not presented or len(presented) > MAX_KEY_LENGTH:
            return None
        candidate = _digest(presented)
        found: Optional[Tier] = None
        for digest, tier in self.entries:
            if hmac.compare_digest(candidate, digest) and found is None:
                found = tier
        return found


# Read on first use, not at import: ``main`` loads ``backend/.env`` after its
# imports, and keys set there must count.
_KEYRING: Optional[Keyring] = None


def keyring() -> Keyring:
    global _KEYRING
    if _KEYRING is None:
        _KEYRING = Keyring.from_env()
    return _KEYRING


def reload(environ: Mapping[str, str] = os.environ) -> Keyring:
    """Read the keys from the environment again (tests, and after a rotation)."""
    global _KEYRING
    _KEYRING = Keyring.from_env(environ)
    return _KEYRING


# A demo key's own budget for every protected request, scoring included: lower
# than anything a full key meets, so the public key cannot be used for bulk work.
# DEMO_PER_VISITOR_DAY caps each visitor (the address the site's proxy vouches
# for) per UTC day, so one connection cannot spend the shared daily total.
DEMO_REQUESTS = limits.Budget(
    per_minute=limits._env_int("DEMO_PER_MINUTE", 30),
    per_day=limits._env_int("DEMO_PER_DAY", 2000),
    per_visitor_day=limits._env_int("DEMO_PER_VISITOR_DAY", 150),
)
