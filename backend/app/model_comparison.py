"""Explanation options compared on quality, speed and cost, with measured numbers.

The options are the deterministic template and every model in
``backend/config/model_prices.json`` (the free-tier Gemini models that support
structured output). Each is run on the same fixed cases from the faithfulness
evaluation (``faithfulness.build_sample``), and graded by the same checks, so
the numbers are comparable with ``evaluation/faithfulness.md``.

Model replies come from the faithfulness cache, which stores each reply with the
token usage the API reported and the latency measured when it was fetched.
``compare_models`` reads only the cache and the price table: it calls nothing and
writes nothing, so it can be called as a function. ``main`` is the only part that
calls a model (for cases missing from the cache, within a per-model budget) and
the only part that writes the report.

Cost is an estimate at paid Standard-tier rates. The free tier costs nothing;
the estimate is what the same traffic would cost once it no longer fits there.

    python -m app.model_comparison                 # report from the cache only
    python -m app.model_comparison --calls 60      # first fetch up to 60 new replies per model
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from .explainer import _fallback
from .faithfulness import (
    BACKEND_DIR,
    Case,
    ReplyCache,
    build_sample,
    case_prompts,
    evaluate_faithfulness,
    fetch_order,
    fetch_replies,
    prompt_key,
)

PRICES_PATH = BACKEND_DIR / "config" / "model_prices.json"
REPORT_PATH = BACKEND_DIR / "evaluation" / "model_comparison.md"

# How many cases each option is run on: the first of ``fetch_order`` over the
# faithfulness sample, which interleaves kind and risk level, so any prefix is
# balanced. Small enough to fit a free tier's daily quota per model.
DEFAULT_CASES = 60
TEMPLATE = "template"


# --- Prices -------------------------------------------------------------------------


@dataclass(frozen=True)
class PricePeriod:
    effective_from: Optional[date]
    effective_until: Optional[date]
    input: Decimal  # per ``per_tokens`` input tokens
    output: Decimal  # per ``per_tokens`` output tokens, thinking included

    def covers(self, day: date) -> bool:
        return (self.effective_from is None or self.effective_from <= day) and (
            self.effective_until is None or day <= self.effective_until
        )


@dataclass(frozen=True)
class ModelPrice:
    model: str
    source_url: str
    retrieved: str
    periods: tuple[PricePeriod, ...]

    def on(self, day: date) -> Optional[PricePeriod]:
        return next((p for p in self.periods if p.covers(day)), None)


@dataclass(frozen=True)
class PriceTable:
    currency: str
    per_tokens: int
    models: dict[str, ModelPrice]


def _day(value: Optional[str]) -> Optional[date]:
    return date.fromisoformat(value) if value else None


def load_prices(path: Path = PRICES_PATH) -> PriceTable:
    raw = json.loads(path.read_text(encoding="utf-8"))
    models = {
        name: ModelPrice(
            name,
            spec["source_url"],
            spec["retrieved"],
            tuple(
                PricePeriod(_day(p.get("effective_from")), _day(p.get("effective_until")),
                            Decimal(p["input"]), Decimal(p["output"]))
                for p in spec["prices"]
            ),
        )
        for name, spec in raw["models"].items()
    }
    return PriceTable(raw["currency"], int(raw["per_tokens"]), models)


# --- Statistics ---------------------------------------------------------------------


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Nearest-rank percentile: the smallest value with at least ``pct`` percent
    of the values at or below it. Deterministic, and always a measured value."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for ``k`` of ``n``."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


# --- Comparison (pure: reads the cache and prices, calls nothing) --------------------


@dataclass
class OptionResult:
    option: str
    n: int
    faithfulness_errors: int  # explanations as a reader is shown them that fail a check
    raw_errors: Optional[int] = None  # model replies, before checks and fallback, that fail a check
    raw_n: Optional[int] = None  # model replies that parsed, so could be checked
    schema_failures: int = 0
    fallbacks: int = 0
    fallback_reasons: Optional[dict[str, int]] = None
    latencies_ms: tuple[float, ...] = ()
    input_tokens: tuple[int, ...] = ()
    output_tokens: tuple[int, ...] = ()
    thinking_tokens: tuple[int, ...] = ()
    costs: tuple[Decimal, ...] = ()  # per explanation, at the price on the report date
    later_costs: Optional[dict[str, tuple[Decimal, ...]]] = None  # at each later scheduled price
    usage_reported: int = 0

    @property
    def p50_ms(self) -> Optional[float]:
        return percentile(self.latencies_ms, 50)

    @property
    def p95_ms(self) -> Optional[float]:
        return percentile(self.latencies_ms, 95)

    def mean(self, values: Sequence[Any]) -> Optional[float]:
        return sum(values) / len(values) if values else None

    def cost_per_1000(self, costs: Optional[Sequence[Decimal]] = None) -> Optional[Decimal]:
        costs = self.costs if costs is None else costs
        if self.option == TEMPLATE:
            return Decimal(0)
        return sum(costs, Decimal(0)) / len(costs) * 1000 if costs else None


def comparison_cases(cases: Sequence[Case], n: int = DEFAULT_CASES) -> list[Case]:
    """The first ``n`` cases a model would be asked about, balanced across kind and level."""
    return fetch_order(cases)[:n]


def _row(cache: ReplyCache, case: Case, model: str) -> Optional[Mapping[str, Any]]:
    system, user = case_prompts(case)
    return cache.row(prompt_key(model, system, user))


def common_cases(cases: Sequence[Case], cache: ReplyCache, models: Sequence[str]) -> tuple[list[Case], list[str]]:
    """The cases every measured model has a cached reply for, and those models.
    A model with no cached reply at all is left out (reported as not measured)
    rather than shrinking the common sample to nothing."""
    measured = [m for m in models if any(_row(cache, c, m) is not None for c in cases)]
    common = [c for c in cases if all(_row(cache, c, m) is not None for m in measured)]
    return common, measured


def _template_result(cases: Sequence[Case], clock: Callable[[], float]) -> OptionResult:
    from .faithfulness import run_checks, template_explanation

    latencies, errors = [], 0
    for case in cases:
        started = clock()
        _fallback(case.subject, case.assessment, case.rules, "no_api_key")
        latencies.append((clock() - started) * 1000)
        body, action = template_explanation(case)
        fired = [f.rule for f in case.assessment.flags]
        if any(run_checks(case, body, action, fired).values()):
            errors += 1
    return OptionResult(TEMPLATE, len(cases), errors, latencies_ms=tuple(latencies))


def _cost(price: Optional[PricePeriod], per_tokens: int, tokens_in: Optional[int], tokens_out: Optional[int]) -> Optional[Decimal]:
    if price is None or tokens_in is None or tokens_out is None:
        return None
    return (Decimal(tokens_in) * price.input + Decimal(tokens_out) * price.output) / Decimal(per_tokens)


def _model_result(cases: Sequence[Case], cache: ReplyCache, model: str, prices: PriceTable, on: date) -> OptionResult:
    result = evaluate_faithfulness(cases, cache, model)
    shown = [g for g in result["graded"] if g.source == "gemini_shown"]
    raw = [g for g in result["graded"] if g.source == "gemini_reply"]
    reasons = {k: v for k, v in result["fallback_reasons"].items() if k not in ("no_indicators", "none (model reply shown)")}

    price = prices.models.get(model)
    now = price.on(on) if price else None
    later_periods = [p for p in (price.periods if price else ()) if p.effective_from and p.effective_from > on]

    latencies, t_in, t_out, t_think, costs, reported = [], [], [], [], [], 0
    later: dict[str, list[Decimal]] = {p.effective_from.isoformat(): [] for p in later_periods}
    for case in cases:
        row = _row(cache, case, model) or {}
        if isinstance(row.get("latency_ms"), (int, float)):
            latencies.append(float(row["latency_ms"]))
        usage = row.get("usage") or {}
        tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
        if isinstance(tin, int) and isinstance(tout, int):
            reported += 1
            t_in.append(tin)
            t_out.append(tout)
            if isinstance(usage.get("thinking_tokens"), int):
                t_think.append(usage["thinking_tokens"])
            cost = _cost(now, prices.per_tokens, tin, tout)
            if cost is not None:
                costs.append(cost)
            for p in later_periods:
                later[p.effective_from.isoformat()].append(_cost(p, prices.per_tokens, tin, tout))

    return OptionResult(
        model,
        n=len(shown),
        faithfulness_errors=sum(1 for g in shown if g.failed),
        raw_errors=sum(1 for g in raw if g.failed),
        raw_n=len(raw),
        schema_failures=len(result["schema_failures"]),
        fallbacks=sum(reasons.values()),
        fallback_reasons=reasons,
        latencies_ms=tuple(latencies),
        input_tokens=tuple(t_in),
        output_tokens=tuple(t_out),
        thinking_tokens=tuple(t_think),
        costs=tuple(costs),
        later_costs={k: tuple(v) for k, v in later.items()},
        usage_reported=reported,
    )


def compare_models(
    cases: Sequence[Case],
    cache: ReplyCache,
    models: Sequence[str],
    prices: PriceTable,
    on: date,
    clock: Callable[[], float] = time.perf_counter,
) -> dict[str, Any]:
    """Every option on the same cases: the cases every measured model has a
    cached reply for. In-process; no network, no files written."""
    common, measured = common_cases(cases, cache, models)
    results = [_template_result(common, clock)] + [_model_result(common, cache, m, prices, on) for m in measured]
    return {
        "on": on,
        "requested_cases": len(cases),
        "cases": len(common),
        "kinds": {k: sum(1 for c in common if c.kind == k) for k in ("transaction", "message")},
        "levels": {lvl: sum(1 for c in common if c.assessment.risk_level.value == lvl)
                   for lvl in ("low", "medium", "high", "critical")},
        "results": results,
        "not_measured": [m for m in models if m not in measured],
        "recommendation": recommend(results),
    }


def recommend(results: Sequence[OptionResult]) -> Optional[dict[str, Any]]:
    """The rule, stated so it can be checked: among measured models, keep those
    whose as-shown faithfulness error rate and fallback rate both fall within the
    95% interval of the best model on that measure (no measurable difference),
    then take the cheapest, then the fastest at p95. ``None`` when no model was
    measured."""
    models = [r for r in results if r.option != TEMPLATE and r.n]
    if not models:
        return None
    best_err = min(models, key=lambda r: r.faithfulness_errors / r.n)
    best_fb = min(models, key=lambda r: r.fallbacks / r.n)
    err_hi = wilson(best_err.faithfulness_errors, best_err.n)[1]
    fb_hi = wilson(best_fb.fallbacks, best_fb.n)[1]
    eligible = [r for r in models if r.faithfulness_errors / r.n <= err_hi and r.fallbacks / r.n <= fb_hi]
    big = Decimal("Infinity")
    chosen = min(eligible, key=lambda r: (r.cost_per_1000() if r.cost_per_1000() is not None else big,
                                          r.p95_ms if r.p95_ms is not None else math.inf))
    return {"model": chosen.option, "eligible": [r.option for r in eligible],
            "best_error": best_err.option, "best_fallback": best_fb.option}


# --- Report -------------------------------------------------------------------------


def _pct(k: Optional[int], n: Optional[int]) -> str:
    if not n or k is None:
        return "–"
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f}% ({k}/{n}; 95% CI {100 * lo:.0f}–{100 * hi:.0f}%)"


def _ms(value: Optional[float]) -> str:
    if value is None:
        return "–"
    return f"{value:.3f} ms" if value < 1 else f"{value:,.0f} ms"


def _tokens(r: OptionResult) -> str:
    if r.option == TEMPLATE:
        return "0"
    if not r.input_tokens:
        return "not reported"
    think = f", of which {r.mean(r.thinking_tokens):,.0f} thinking" if r.thinking_tokens else ""
    return f"{r.mean(r.input_tokens):,.0f} in / {r.mean(r.output_tokens):,.0f} out{think}"


def _money(value: Optional[Decimal]) -> str:
    return "–" if value is None else f"${value.quantize(Decimal('0.0001'))}"


def markdown(comparison: Mapping[str, Any], prices: PriceTable) -> str:
    on: date = comparison["on"]
    results: list[OptionResult] = comparison["results"]
    lines = [
        "# Explanation options: quality, speed and cost",
        "",
        f"Generated by `python -m app.model_comparison` on {on.isoformat()}. Every figure below is measured or",
        "computed from measurements; nothing is estimated except cost, which applies the price table to measured tokens.",
        "",
        "## Sample",
        "",
        f"The same {comparison['cases']} cases for every option ({comparison['kinds']['transaction']} transactions,",
        f"{comparison['kinds']['message']} messages; by risk level: "
        + ", ".join(f"{v} {k}" for k, v in comparison["levels"].items()) + ").",
        f"They are the first {comparison['requested_cases']} cases with indicators from the faithfulness sample",
        "(`faithfulness.build_sample`, seed 2026), interleaved by kind and risk level, narrowed to those every measured",
        "model has a cached reply for. Cases with no indicators are left out: the model is never asked about them.",
        "",
    ]
    if comparison["not_measured"]:
        lines += [
            "**Not measured:** " + ", ".join(f"`{m}`" for m in comparison["not_measured"])
            + ": no cached replies. Add `GEMINI_API_KEY` to `backend/.env` and run",
            "`python -m app.model_comparison --calls 60`.",
            "",
        ]
    lines += [
        "## Results",
        "",
        "| Option | Faithfulness error rate (as shown) | Schema-failure rate | Fallback rate | p50 latency | p95 latency "
        "| Tokens per explanation (mean) | Est. cost per 1,000 |",
        "|---|---|---|---|---:|---:|---|---:|",
    ]
    for r in results:
        name = "Deterministic template" if r.option == TEMPLATE else f"`{r.option}`"
        schema = "0.0% (cannot fail)" if r.option == TEMPLATE else _pct(r.schema_failures, r.n)
        fallback = "n/a (is the fallback)" if r.option == TEMPLATE else _pct(r.fallbacks, r.n)
        lines.append(f"| {name} | {_pct(r.faithfulness_errors, r.n)} | {schema} | {fallback} | {_ms(r.p50_ms)} "
                     f"| {_ms(r.p95_ms)} | {_tokens(r)} | {_money(r.cost_per_1000())} |")
    lines += [
        "",
        "- **Faithfulness error rate (as shown)**: share of explanations, as a reader would see them after the checks",
        "  and any fallback, that fail at least one of the six faithfulness checks (see `evaluation/faithfulness.md`).",
        "- **Schema-failure rate**: replies that were not JSON matching the structured-output schema.",
        "- **Fallback rate**: replies that failed the schema or a check against the assessment, so the reader was",
        "  shown the template instead. A reply that passes every structured check is shown as written.",
        "- **Latency**: wall-clock time per call, request to full reply, measured when the reply was fetched",
        "  (nearest-rank percentiles). For the template, time to build the explanation in-process.",
        "- **Tokens**: from the API's usage metadata. Output counts everything billed as output, thinking included.",
        "",
    ]
    model_rows = [r for r in results if r.option != TEMPLATE]
    if model_rows:
        lines += ["### Model replies before the checks", "",
                  "| Model | Replies failing a faithfulness check (raw) | Why replies fell back | Usage reported |",
                  "|---|---|---|---|"]
        for r in model_rows:
            why = ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in sorted((r.fallback_reasons or {}).items())) or "none"
            lines.append(f"| `{r.option}` | {_pct(r.raw_errors, r.raw_n)} | {why} | {r.usage_reported}/{r.n} |")
        lines.append("")

    lines += [
        "## Cost",
        "",
        "**The free tier costs nothing.** The estimates are what the same explanations would cost at paid",
        f"Standard-tier rates in force on {on.isoformat()}: mean measured input and output tokens per explanation",
        f"× the price per {prices.per_tokens:,} tokens, × 1,000. Prices come from `backend/config/model_prices.json`:",
        "",
        "| Model | Input | Output (thinking included) | In force | Source | Retrieved |",
        "|---|---:|---:|---|---|---|",
    ]
    for m in prices.models.values():
        for p in m.periods:
            span = f"{p.effective_from or '…'} to {p.effective_until or '…'}"
            lines.append(f"| `{m.model}` | ${p.input} | ${p.output} | {span} | {m.source_url} | {m.retrieved} |")
    for r in model_rows:
        for start, costs in (r.later_costs or {}).items():
            if costs:
                lines.append(f"\n`{r.option}` at the price in force from {start}: {_money(r.cost_per_1000(costs))} per 1,000.")
    lines += ["", "## Recommendation", ""]
    rec = comparison["recommendation"]
    if rec is None:
        lines += [
            "Pending: no model has been measured yet, so there is nothing to recommend between. Until then the",
            "template is what every reader sees whenever the model is unavailable, and its row above is measured.",
        ]
    else:
        lines += [
            f"Rule applied: **`{rec['model']}`**. Among measured models, those whose faithfulness error rate and",
            "fallback rate are both within the 95% interval of the best model on that measure are treated as equal",
            f"on quality ({', '.join(f'`{m}`' for m in rec['eligible'])}); the cheapest of them is chosen, then the",
            "fastest at p95. Apply it by setting `models.gemini` in `backend/config/models.json`, or `LLM_MODEL`",
            "on the host.",
            "",
            tradeoff(results, rec),
        ]
    lines.append("")
    return "\n".join(lines)


def _short(r: OptionResult) -> str:
    return (f"`{r.option}`: {100 * r.faithfulness_errors / r.n:.1f}% errors as shown, "
            f"{100 * r.fallbacks / r.n:.1f}% fallback, p95 {_ms(r.p95_ms)}, {_money(r.cost_per_1000())} per 1,000")


def tradeoff(results: Sequence[OptionResult], rec: Mapping[str, Any]) -> str:
    """The trade-off in one paragraph, every figure taken from ``results``."""
    by = {r.option: r for r in results}
    chosen, template = by[rec["model"]], by[TEMPLATE]
    others = [r for r in results if r.option not in (TEMPLATE, chosen.option) and r.n]
    parts = [f"**Trade-off.** {_short(chosen)}."]
    if others:
        parts.append("The alternatives measured " + "; ".join(_short(r) for r in others) + ".")
        dearer = [r for r in others if r.option in rec["eligible"]]
        if dearer:
            parts.append("On this sample their quality is not measurably different, so paying more buys nothing here.")
        worse = [r for r in others if r.option not in rec["eligible"]]
        if worse:
            parts.append("Those outside the 95% interval are measurably worse on faithfulness or fallbacks: "
                         + ", ".join(f"`{r.option}`" for r in worse) + ".")
    parts.append(
        f"The template is the floor every option falls back to: {100 * template.faithfulness_errors / template.n:.1f}% "
        "errors, no model call, sub-millisecond, free. What a model adds is readability, which these checks do not "
        "measure (the human grades in `evaluation/faithfulness.md` do), at the cost of "
        f"{_ms(chosen.p50_ms)} typical latency and a fallback rate of {100 * chosen.fallbacks / chosen.n:.1f}%. "
        f"The sample is {chosen.n} cases, so differences inside the intervals above are noise, not ranking."
    )
    return " ".join(parts)


# --- Command line -------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.getLogger("app.explainer").setLevel(logging.ERROR)
    parser = argparse.ArgumentParser(description="Compare explanation options on quality, speed and cost.")
    parser.add_argument("--calls", type=int, default=0, help="new model calls allowed per model this run (default 0: cache only)")
    parser.add_argument("--cases", type=int, default=DEFAULT_CASES, help="cases per option")
    parser.add_argument("--pause", type=float, default=12.5, help="seconds between model calls")
    parser.add_argument("--models", default="", help="comma-separated model ids (default: every model in the price table)")
    parser.add_argument("--today", default="", help="price date, YYYY-MM-DD (default: today)")
    args = parser.parse_args(argv)

    from . import llm

    prices = load_prices()
    configured = llm.model_name() or llm.DEFAULT_MODELS.get("gemini", "")
    models = [m.strip() for m in args.models.split(",") if m.strip()] or list(
        dict.fromkeys([m for m in (configured, *prices.models) if m])
    )
    cases = comparison_cases(build_sample(), args.cases)
    cache = ReplyCache()
    if args.calls:
        try:
            from dotenv import load_dotenv

            load_dotenv(BACKEND_DIR / ".env")
        except ImportError:
            pass
        client = llm.openai_client()
        if client is None:
            print("No model configured (set GEMINI_API_KEY in backend/.env); reporting from the cache only.")
        else:
            for model in models:
                fetched = fetch_replies(cases, cache, client, model, args.calls, args.pause)
                print(f"{model}: calls {fetched.calls}, stored {fetched.stored}, errors {len(fetched.errors)}"
                      + (f", stopped: {fetched.stopped}" if fetched.stopped else ""))

    on = date.fromisoformat(args.today) if args.today else date.today()
    comparison = compare_models(cases, cache, models, prices, on)
    report = markdown(comparison, prices)
    REPORT_PATH.write_text(report, encoding="utf-8")
    print(report[report.index("## Results"):report.index("## Cost")].strip())
    print(f"\nWrote {REPORT_PATH.relative_to(BACKEND_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
