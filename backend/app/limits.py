"""Budgets for language-model calls and writes on a public demo.

Scoring never consumes a budget: only the calls that reach a model provider do,
and analyst reviews, which write to the store. A visitor who runs out still
gets every score, breakdown and indicator.

Independent budgets, each with a per-visitor rate and a daily total:

- ``QUESTIONS`` for ``/ask``. One question can take several model turns.
- ``EXPLANATIONS`` for plain-English explanations.
- ``REVIEWS`` for analyst review decisions.

Limits come from the environment so a deployment can tune them to its
provider's quota without a code change. Counters live in memory, which suits a
single free-tier instance; they reset when the process restarts.
"""

from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import Request

Denial = Literal["visitor", "daily", "visitor_daily"]


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


@dataclass
class Budget:
    """At most ``per_minute`` calls per visitor in any 60 seconds, at most
    ``per_day`` calls in total per UTC day, and at most ``per_visitor_day``
    calls per visitor per UTC day. Zero disables that limit."""

    per_minute: int
    per_day: int
    per_visitor_day: int = 0
    _recent: dict[str, deque] = field(default_factory=lambda: defaultdict(deque))
    _day: str = ""
    _day_count: int = 0
    # Today's calls per visitor; cleared when the UTC day changes, so it holds
    # at most one day's visitors.
    _visitor_day: dict[str, int] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def take(self, visitor: str, now: Optional[float] = None) -> Optional[Denial]:
        """Spend one call for ``visitor``. Returns ``None`` when allowed, or
        which limit refused it. A refused call spends nothing."""
        now = time.time() if now is None else now
        today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        with self._lock:
            if today != self._day:
                self._day, self._day_count = today, 0
                self._visitor_day.clear()
            if self.per_day and self._day_count >= self.per_day:
                return "daily"
            if self.per_visitor_day and self._visitor_day.get(visitor, 0) >= self.per_visitor_day:
                return "visitor_daily"
            recent = self._recent[visitor]
            while recent and now - recent[0] >= 60:
                recent.popleft()
            if self.per_minute and len(recent) >= self.per_minute:
                return "visitor"
            recent.append(now)
            self._day_count += 1
            if self.per_visitor_day:
                self._visitor_day[visitor] = self._visitor_day.get(visitor, 0) + 1
            # Forget visitors with no recent calls so the map stays small.
            if len(self._recent) > 10_000:
                for key in [k for k, q in self._recent.items() if not q or now - q[-1] >= 60]:
                    del self._recent[key]
            return None

    def reset(self) -> None:
        with self._lock:
            self._recent.clear()
            self._visitor_day.clear()
            self._day, self._day_count = "", 0


QUESTIONS = Budget(
    per_minute=_env_int("ASK_PER_MINUTE", 5),
    per_day=_env_int("ASK_PER_DAY", 100),
)
EXPLANATIONS = Budget(
    per_minute=_env_int("EXPLAIN_PER_MINUTE", 20),
    per_day=_env_int("EXPLAIN_PER_DAY", 500),
)
# Analyst reviews are writes to a shared store, not model calls, but on a public
# demo they get the same kind of budget so one visitor cannot flood it.
REVIEWS = Budget(
    per_minute=_env_int("REVIEW_PER_MINUTE", 20),
    per_day=_env_int("REVIEW_PER_DAY", 1000),
)
# Answers to simulated customer confirmations. Tight, because each attempt is
# also a guess at a token: spent before the token is checked.
CONFIRMATIONS = Budget(
    per_minute=_env_int("CONFIRM_PER_MINUTE", 10),
    per_day=_env_int("CONFIRM_PER_DAY", 500),
)

# The analyst chat (``/ask/chat``). The free Gemini tier allows few requests a
# day and one answer can take several model calls, so two budgets:
# - ``ASK_CHAT_ANSWERS``: answers that reach the model, on the demo key. A full
#   key spends ``QUESTIONS`` instead. Cached answers and deterministic replies
#   (refusals, templates) spend nothing.
# - ``ASK_CHAT_MODEL_CALLS``: every model round, any key, as a hard ceiling, so
#   a run of four-step answers cannot exceed the provider's daily quota.
ASK_CHAT_ANSWERS = Budget(
    per_minute=_env_int("ASK_CHAT_PER_MINUTE", 5),
    per_day=_env_int("ASK_CHAT_ANSWERS_PER_DAY", 15),
)
ASK_CHAT_MODEL_CALLS = Budget(
    per_minute=0,
    per_day=_env_int("ASK_CHAT_MODEL_CALLS_PER_DAY", 60),
)


def visitor(request: Request) -> str:
    """The client address. A request from the site's own proxy carries the
    visitor's address, which the key middleware in ``main.py`` has already
    checked (a key in ``PROXY_API_KEYS`` and a valid IP address) and stored on
    the request; nothing else can set it. Otherwise, behind Render's proxy the
    real address is the last ``X-Forwarded-For`` entry, the one the proxy itself
    appended; earlier entries are whatever the client sent and are not trusted."""
    vouched = request.scope.get("state", {}).get("visitor")
    if vouched:
        return vouched
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"
