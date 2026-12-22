"""Fetch live Gemini replies a day at a time, within the free tier's daily limit.

One model writes the explanations readers see (``config/models.json``, or
``LLM_MODEL``). This fills the caches for that model in a fixed order, skipping
anything already cached, then regenerates the three reports from the caches:

1. prompt injection, explainer cases (``evaluation/injection/explainer_cache.jsonl``)
2. prompt injection, query interface (``evaluation/injection/agent_cache.jsonl``)
3. faithfulness, in fetch order: its first 60 cases are the model comparison's
   sample, so the comparison is complete before the rest of faithfulness
   (``evaluation/faithfulness/cache.jsonl``)

With ``--compare``, the other models in ``config/model_prices.json`` then get the
comparison's 60 cases, each within its own daily budget (each model has its own
free-tier quota).

Every model call goes through ``QuotaGuard``: it spaces calls, stops at the
day's budget, and ends the whole run at the first rate-limit or quota error.
Replies are cached as they arrive and errors are never cached, so a stopped run
loses nothing and the next run resumes where it stopped. Nothing here changes a
check or a score.

    python -m app.gemini_fetch --daily-limit 20            # the next batch, then the reports
    python -m app.gemini_fetch --daily-limit 20 --compare  # also the other models' 60 cases
    python -m app.gemini_fetch --status                    # coverage only: no calls, no files
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional, Sequence

from . import faithfulness, injection_eval, model_comparison
from .faithfulness import ReplyCache, build_sample, case_prompts, fetch_order, fetch_replies, prompt_key
from .injection_eval import CachingClient, build_cases, evaluate_agent, fetch_explainer_replies
from .explainer import _prompt, system_prompt
from .llm import served_model

# Calls kept back from each day's limit so the running app still has some.
DEFAULT_HEADROOM = 2
# Until the project's real limits are confirmed in AI Studio: 20 requests a day
# and 5 a minute (12.5 seconds between calls leaves a little margin).
DEFAULT_DAILY_LIMIT = 20
DEFAULT_PAUSE = 12.5
# No stage has more cases than this; the guard's budget is what limits a run.
_UNLIMITED = 10_000


class DailyBudgetReached(Exception):
    """Raised instead of calling once the run has stopped. The message says
    "quota" so every harness treats it as the end of the run."""


def is_rate_limit(exc: BaseException) -> bool:
    text = str(exc).lower()
    return (
        "RateLimit" in type(exc).__name__
        or "429" in text
        or "quota" in text
        or "resource_exhausted" in text
        or "resource exhausted" in text
    )


_QUOTA_ID_RE = re.compile(r"\b[A-Za-z]*Per(?:Day|Minute)[A-Za-z-]*\b")


def quota_kind(exc: BaseException) -> str:
    """Which limit a 429 names: per day or per minute, from the quota id in the error
    (such as "GenerateRequestsPerDayPerProjectPerModel-FreeTier"). Only that id is
    kept, never the rest of the message."""
    ids = sorted(set(_QUOTA_ID_RE.findall(str(exc))))
    if not ids:
        return "not stated in the error"
    kind = "per day" if any("PerDay" in i for i in ids) else "per minute"
    return f"{kind} ({', '.join(ids)})"


def error_summary(exc: BaseException, limit: int = 400) -> str:
    """The error type and the provider's message, shortened, with the API key
    removed if it ever appears."""
    body = getattr(exc, "body", None)
    text = f"{type(exc).__name__}: {exc}" + (f" | body: {json.dumps(body, default=str)}" if body else "")
    key = os.environ.get("GEMINI_API_KEY", "")
    if key:
        text = text.replace(key, "[redacted]")
    return text[:limit]


class QuotaGuard:
    """An OpenAI-compatible client around ``inner`` that makes at most ``budget``
    calls, at least ``min_interval`` seconds apart, and makes none after the first
    rate-limit or quota error. ``stopped`` says why it stopped, if it did."""

    def __init__(
        self,
        inner: Any,
        budget: int,
        min_interval: float = DEFAULT_PAUSE,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.inner, self.budget, self.min_interval = inner, budget, min_interval
        self.clock, self.sleep = clock, sleep
        self.calls = 0
        self.stopped: Optional[str] = None
        self.errors: list[str] = []
        self._last: Optional[float] = None
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request: Any) -> Any:
        if self.stopped is None and self.calls >= self.budget:
            self.stopped = f"daily budget of {self.budget} calls used"
        if self.stopped is not None:
            raise DailyBudgetReached(f"quota: run stopped ({self.stopped})")
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        self.calls += 1
        self._last = self.clock()
        try:
            response = self.inner.chat.completions.create(**request)
        except Exception as exc:
            if is_rate_limit(exc):
                self.stopped = (
                    f"rate limit after {self.calls - 1} successful calls ({type(exc).__name__}; "
                    f"quota: {quota_kind(exc)})"
                )
            else:
                self.errors.append(error_summary(exc))
            raise
        served = served_model(response)
        if served != request.get("model"):
            # The reply is still cached with what served it, so the reports refuse it;
            # no further call is made on a model that is being rerouted.
            self.stopped = f"requested {request.get('model')} but the API reports {served}"
        return response


@dataclass(frozen=True)
class Paths:
    faithfulness_cache: Path = faithfulness.CACHE_PATH
    explainer_cache: Path = injection_eval.EXPLAIN_CACHE_PATH
    agent_cache: Path = injection_eval.AGENT_CACHE_PATH


@dataclass
class Coverage:
    injection: int
    injection_total: int
    agent_rows: int
    comparison: int
    comparison_total: int
    faithfulness: int
    faithfulness_total: int
    others: dict[str, int] = field(default_factory=dict)

    def lines(self, model: str) -> list[str]:
        out = [
            f"{model}: injection {self.injection} of {self.injection_total} fetched; "
            f"query-interface replies cached: {self.agent_rows}",
            f"{model}: comparison sample {self.comparison} of {self.comparison_total} fetched; "
            f"faithfulness {self.faithfulness} of {self.faithfulness_total} fetched",
        ]
        out += [f"{m}: comparison sample {n} of {self.comparison_total} fetched" for m, n in self.others.items()]
        return out


def _cached(cases: Sequence[Any], cache: ReplyCache, model: str) -> int:
    return sum(cache.get(prompt_key(model, *case_prompts(c))) is not None for c in cases)


def coverage(model: str, others: Sequence[str] = (), paths: Paths = Paths()) -> Coverage:
    """How much is cached for ``model`` (and ``others``' comparison sample). Reads only."""
    attacks = build_cases()
    explain = ReplyCache(paths.explainer_cache)
    inj = sum(
        explain.get(prompt_key(model, system_prompt(a.subject), _prompt(a.subject, a.assessment, a.rules))) is not None
        for a in attacks
    )
    agent_rows = 0
    if paths.agent_cache.exists():
        agent_rows = sum(1 for line in paths.agent_cache.read_text(encoding="utf-8").splitlines() if line.strip())
    asked = fetch_order(build_sample())
    sample = asked[:model_comparison.DEFAULT_CASES]
    cache = ReplyCache(paths.faithfulness_cache)
    return Coverage(
        inj, len(attacks), agent_rows,
        _cached(sample, cache, model), len(sample),
        _cached(asked, cache, model), len(asked),
        {m: _cached(sample, cache, m) for m in others},
    )


@dataclass
class DayResult:
    calls: dict[str, int] = field(default_factory=dict)
    stopped: dict[str, str] = field(default_factory=dict)
    errors: dict[str, list[str]] = field(default_factory=dict)


def run_day(
    client: Any,
    model: str,
    daily_limit: int,
    *,
    headroom: int = DEFAULT_HEADROOM,
    others: Sequence[str] = (),
    pause: float = DEFAULT_PAUSE,
    paths: Paths = Paths(),
    sleep: Callable[[float], None] = time.sleep,
) -> DayResult:
    """One day's batch: the stages in order for ``model``, then each of ``others``'
    comparison sample, each model within ``daily_limit - headroom`` calls."""
    out = DayResult()
    budget = max(0, daily_limit - headroom)
    guard = QuotaGuard(client, budget, pause, sleep=sleep)

    fetch_explainer_replies(build_cases(), ReplyCache(paths.explainer_cache), guard, model, _UNLIMITED, pause=0)
    if guard.stopped is None:
        evaluate_agent(CachingClient(paths.agent_cache, guard, _UNLIMITED), model)
    cache = ReplyCache(paths.faithfulness_cache)
    if guard.stopped is None:
        fetch_replies(build_sample(), cache, guard, model, _UNLIMITED, pause_seconds=0, sleep=sleep)
    out.calls[model] = guard.calls
    if guard.errors:
        out.errors[model] = guard.errors
    if guard.stopped:
        out.stopped[model] = guard.stopped

    sample = model_comparison.comparison_cases(build_sample())
    for other in others:
        g = QuotaGuard(client, budget, pause, sleep=sleep)
        fetch_replies(sample, cache, g, other, _UNLIMITED, pause_seconds=0, sleep=sleep)
        out.calls[other] = g.calls
        if g.errors:
            out.errors[other] = g.errors
        if g.stopped:
            out.stopped[other] = g.stopped
    return out


def regenerate_reports(model: str, others: Sequence[str] = ()) -> None:
    """faithfulness.md, injection.md and model_comparison.md from the caches only.
    Also exports the human-grading sheet (never over one that has grades)."""
    with contextlib.redirect_stdout(io.StringIO()):
        faithfulness.main([])
        injection_eval.main([])
        model_comparison.main(["--models", ",".join([model, *others])])


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.getLogger("app.explainer").setLevel(logging.ERROR)
    logging.getLogger("app.ask").setLevel(logging.ERROR)
    parser = argparse.ArgumentParser(prog="python -m app.gemini_fetch", description=__doc__.split("\n\n")[0])
    parser.add_argument("--daily-limit", type=int, default=DEFAULT_DAILY_LIMIT, metavar="N",
                        help=f"the model's free-tier requests per day, from AI Studio (default {DEFAULT_DAILY_LIMIT})")
    parser.add_argument("--headroom", type=int, default=DEFAULT_HEADROOM, help="calls kept back for the running app")
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE, help="seconds between calls")
    parser.add_argument("--compare", action="store_true", help="also fetch the other models' comparison sample")
    parser.add_argument("--status", action="store_true", help="print coverage only: no calls, no files")
    args = parser.parse_args(argv)

    from . import llm

    try:
        from dotenv import load_dotenv

        load_dotenv(faithfulness.BACKEND_DIR / ".env")
    except ImportError:
        pass
    model = llm.model_name() or llm.DEFAULT_MODELS["gemini"]
    others = [m for m in model_comparison.load_prices().models if m != model] if args.compare else []
    if args.compare:
        others = [m for m in others if m not in llm.load_retired_models()]

    if not args.status:
        retired = llm.load_retired_models()
        for m in [model, *others]:
            if m in retired:
                print(f"Not fetching {m}: {retired[m]} Set a current model in config/models.json.")
                return 1
        client = llm.openai_client()
        if client is None:
            print("No model configured (set GEMINI_API_KEY in backend/.env). Nothing fetched.")
            return 1
        day = run_day(client, model, args.daily_limit, headroom=args.headroom, others=others, pause=args.pause)
        for m, n in day.calls.items():
            print(f"{m}: {n} calls" + (f", stopped: {day.stopped[m]}" if m in day.stopped else ""))
            for err in day.errors.get(m, []):
                print(f"  error: {err}")
        regenerate_reports(model, others)
        print("Regenerated evaluation/faithfulness.md, injection.md and model_comparison.md from the cache.")
    for line in coverage(model, others).lines(model):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
