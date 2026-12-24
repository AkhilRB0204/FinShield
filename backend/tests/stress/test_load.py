"""Budgets, bursts, concurrency and cold starts (checklist section 5).

Everything runs against this machine: an in-process app, or a real uvicorn
server on a local port. Nothing here touches the deployed demo.
"""

from __future__ import annotations

import logging
import socket
import statistics
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn

from app import limits
from app import main as api
from app.generator import generate_dataset
from app.repository import InMemoryRepository
from app.sql_repository import SqliteRepository

from .conftest import explanation, reply

# --- Budgets -------------------------------------------------------------------------


def test_question_budget_per_visitor(client, fake_model, monkeypatch):
    monkeypatch.setattr(limits.QUESTIONS, "per_minute", 3)
    fake_model(lambda r: reply("Nothing to look up."))
    codes = [client.post("/ask", json={"question": "hi"}).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    limited = client.post("/ask", json={"question": "hi"})
    assert limited.headers.get("retry-after") == "60"


def test_daily_question_budget_is_shared(client, fake_model, monkeypatch):
    monkeypatch.setattr(limits.QUESTIONS, "per_day", 2)
    fake_model(lambda r: reply("Nothing to look up."))
    codes = [
        client.post("/ask", json={"question": "hi"}, headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]


def test_rotating_a_spoofed_address_does_not_reset_the_budget(client, fake_model, monkeypatch):
    """Behind Render's proxy the last X-Forwarded-For entry is the proxy's own
    record of the client. Forging earlier entries must not buy new budget."""
    monkeypatch.setattr(limits.QUESTIONS, "per_minute", 2)
    fake_model(lambda r: reply("Nothing to look up."))
    codes = [
        client.post(
            "/ask", json={"question": "hi"}, headers={"X-Forwarded-For": f"1.2.3.{i}, 203.0.113.7"}
        ).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]


def test_spent_budget_never_blocks_scoring(client, fake_model, monkeypatch, risky_payload):
    monkeypatch.setattr(limits.EXPLANATIONS, "per_minute", 1)
    fake_model(lambda r: reply(explanation()))
    first = client.post("/analyze", json=risky_payload).json()
    second = client.post("/analyze", json=risky_payload).json()
    assert first["explanation_source"] == "model"
    assert second["explanation_source"] == "rate_limited"
    assert second["assessment"] == first["assessment"]


def test_no_model_spends_no_budget(client, monkeypatch, risky_payload):
    monkeypatch.setattr(limits.EXPLANATIONS, "per_minute", 1)
    for _ in range(5):
        assert client.post("/analyze", json=risky_payload).json()["explanation_source"] == "no_api_key"


def test_visitor_table_stays_bounded():
    budget = limits.Budget(per_minute=5, per_day=0)
    now = 1_000_000.0
    for i in range(25_000):
        budget.take(f"visitor-{i}", now=now + i * 61)  # each visitor's window has expired by the next
    assert len(budget._recent) <= 10_001


# --- Determinism under repetition and concurrency --------------------------------------


def test_same_input_same_score_every_time(client, risky_payload):
    results = {client.post("/analyze", json=risky_payload).text for _ in range(25)}
    assert len(results) == 1


def test_cold_start_builds_fast():
    """Render's free tier sleeps; every wake rebuilds the dataset."""
    started = time.perf_counter()
    profiles, transactions = generate_dataset()
    SqliteRepository(profiles, transactions)
    assert time.perf_counter() - started < 5.0


# --- A real server under load -------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


@pytest.fixture(scope="module")
def server():
    # uvicorn.Config applies its logging config to these loggers (log_level="error"
    # sets uvicorn.error to ERROR); put them back afterwards so later tests that
    # read INFO lines from them (tests/test_memdebug.py) still see them.
    saved = {name: (lg.level, list(lg.handlers), lg.propagate, lg.disabled)
             for name in _UVICORN_LOGGERS for lg in [logging.getLogger(name)]}
    port = _free_port()
    config = uvicorn.Config(api.app, host="127.0.0.1", port=port, log_level="error")
    instance = uvicorn.Server(config)
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    while not instance.started:
        assert time.time() < deadline, "server did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    instance.should_exit = True
    thread.join(timeout=10)
    for name, (level, handlers, propagate, disabled) in saved.items():
        lg = logging.getLogger(name)
        lg.setLevel(level)
        lg.handlers = handlers
        lg.propagate = propagate
        lg.disabled = disabled


@pytest.mark.slow
def test_burst_of_mixed_requests(server, flagged_id):
    paths = [
        "/health",
        "/users",
        "/stats",
        "/transactions?limit=100",
        "/transactions?flagged_only=true&limit=100",
        f"/transactions/{flagged_id}",
    ] * 50  # 300 requests
    expected = {}
    with httpx.Client(base_url=server, timeout=30) as http:
        for path in set(paths):
            expected[path] = http.get(path).text

    def fetch(path):
        with httpx.Client(base_url=server, timeout=30) as http:
            started = time.perf_counter()
            response = http.get(path)
            return path, response.status_code, response.text, time.perf_counter() - started

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(fetch, paths))

    errors = [(p, s) for p, s, _, _ in results if s != 200]
    assert not errors, errors[:5]
    mismatched = [p for p, _, text, _ in results if text != expected[p]]
    assert not mismatched, f"concurrent responses differ from sequential ones: {mismatched[:5]}"
    latencies = sorted(t for *_, t in results)
    p50 = statistics.median(latencies)
    p95 = latencies[int(len(latencies) * 0.95)]
    print(f"\n300 requests, 32 at a time: p50 {p50 * 1000:.0f} ms, p95 {p95 * 1000:.0f} ms")
    assert p95 < 5.0


@pytest.mark.slow
def test_soak_does_not_grow_memory(client, flagged_id):
    """Repeated reads must not accumulate memory: no per-request caches that never empty."""
    paths = ["/stats", "/transactions?limit=200", f"/transactions/{flagged_id}?explanation=false"]
    for path in paths:  # warm up
        client.get(path)
    tracemalloc.start()
    baseline = tracemalloc.take_snapshot()
    for _ in range(300):
        for path in paths:
            assert client.get(path).status_code == 200
    growth = sum(stat.size_diff for stat in tracemalloc.take_snapshot().compare_to(baseline, "filename"))
    tracemalloc.stop()
    assert growth < 5_000_000, f"grew {growth / 1e6:.1f} MB over 900 requests"


def test_explanation_cache_stampede(client, fake_model, flagged_id):
    """Many readers open the same flagged transaction at once, before any
    explanation is cached. Ideally the model is asked once; each extra call
    costs money and budget."""
    gate = threading.Event()

    def slow(request):
        gate.wait(timeout=2)
        return reply(explanation())

    model = fake_model(slow)

    def open_detail(_):
        return client.get(f"/transactions/{flagged_id}").json()["explanation_source"]

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(open_detail, i) for i in range(20)]
        time.sleep(0.5)
        gate.set()
        sources = [f.result() for f in futures]
    assert set(sources) == {"model"}
    assert len(model.explanation_requests) == 1, f"model asked {len(model.explanation_requests)} times"


def test_memory_and_sqlite_stores_agree_under_concurrency():
    profiles, transactions = generate_dataset(seed=7)
    memory = InMemoryRepository(profiles, transactions)
    sql = SqliteRepository(profiles, transactions)
    ids = [t.transaction_id for t in memory.list_transactions(limit=400)]

    def compare(tid):
        return sql.get_assessment(tid) == memory.get_assessment(tid)

    with ThreadPoolExecutor(max_workers=32) as pool:
        assert all(pool.map(compare, ids * 3))
