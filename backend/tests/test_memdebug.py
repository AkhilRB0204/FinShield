"""MEM_DEBUG step logging for the SQLite store's startup, and the SQLite version report."""

from __future__ import annotations

import logging
import sqlite3
from datetime import date

from fastapi.testclient import TestClient

from app import main as api
from app.sql_repository import SqliteRepository

STEPS = [
    "sqlite: generate dataset", "sqlite: enrichment", "sqlite: scoring", "sqlite: schema",
    "sqlite: bulk insert customers", "sqlite: bulk insert transactions",
    "sqlite: bulk insert assessments and flags", "sqlite: audit writes", "sqlite: commit",
]


def _messages(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "uvicorn.error.memdebug"]


def test_off_by_default_logs_nothing(caplog, monkeypatch):
    monkeypatch.delenv("MEM_DEBUG", raising=False)
    caplog.set_level(logging.INFO)
    SqliteRepository.from_generated(today=date(2026, 12, 23))
    assert _messages(caplog) == []


def test_each_startup_step_is_logged_before_and_after_in_order(caplog, monkeypatch):
    monkeypatch.setenv("MEM_DEBUG", "1")
    caplog.set_level(logging.INFO)
    SqliteRepository.from_generated(today=date(2026, 12, 23))
    lines = _messages(caplog)
    expected = [f"mem_debug {when} {step}:" for step in STEPS for when in ("before", "after")]
    assert [line.split(": rss")[0] + ":" for line in lines] == expected
    assert all("peak" in line for line in lines)


def test_mem_debug_does_not_change_a_score(monkeypatch):
    plain = SqliteRepository.from_generated(today=date(2026, 12, 23))
    monkeypatch.setenv("MEM_DEBUG", "1")
    debug = SqliteRepository.from_generated(today=date(2026, 12, 23))
    ids = [t.transaction_id for t in plain.list_transactions()]
    assert [plain.get_assessment(i) for i in ids] == [debug.get_assessment(i) for i in ids]


def test_health_and_the_startup_log_report_the_sqlite_version(caplog):
    caplog.set_level(logging.INFO)
    with TestClient(api.app) as client:
        assert client.get("/health").json()["version"]["sqlite"] == sqlite3.sqlite_version
    assert any(r.getMessage().startswith(f"SQLite {sqlite3.sqlite_version} ") for r in caplog.records)
