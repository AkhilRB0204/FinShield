"""MEM_DEBUG=1: log the process's memory before and after each step of a slow startup.

    with mem_step("sqlite: bulk insert transactions"):
        ...

Each step logs one line with resident memory (``VmRSS``) and the peak so far
(``VmHWM``) from ``/proc/self/status``, before and after, so a deploy that runs out
of memory shows the last step that started. Off by default: then ``mem_step`` does
nothing at all. Outside Linux it falls back to the peak from ``resource`` only.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

logger = logging.getLogger("uvicorn.error.memdebug")


def enabled() -> bool:
    return os.environ.get("MEM_DEBUG", "").strip().lower() in ("1", "true", "yes")


def memory_mb() -> tuple[Optional[float], Optional[float]]:
    """(current RSS, peak RSS) in MB."""
    status = Path("/proc/self/status")
    if status.exists():
        fields = dict(line.split(":", 1) for line in status.read_text().splitlines() if ":" in line)
        return int(fields["VmRSS"].split()[0]) / 1024, int(fields["VmHWM"].split()[0]) / 1024
    try:
        import resource
        import sys

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return None, peak / (1024 * 1024 if sys.platform == "darwin" else 1024)
    except Exception:  # noqa: BLE001 - diagnostics never break startup
        return None, None


def _fmt(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.1f} MB"


def log_memory(label: str) -> None:
    if enabled():
        rss, peak = memory_mb()
        logger.info("mem_debug %s: rss %s, peak %s", label, _fmt(rss), _fmt(peak))


@contextmanager
def mem_step(name: str) -> Iterator[None]:
    if not enabled():
        yield
        return
    rss_before, _ = memory_mb()
    log_memory(f"before {name}")
    yield
    rss_after, peak = memory_mb()
    delta = "" if rss_before is None or rss_after is None else f", change {rss_after - rss_before:+.1f} MB"
    logger.info("mem_debug after %s: rss %s, peak %s%s", name, _fmt(rss_after), _fmt(peak), delta)
