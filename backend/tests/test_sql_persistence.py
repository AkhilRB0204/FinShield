"""A SQLite store in a file (``SQLITE_PATH``) survives a restart and a rule change."""

from __future__ import annotations

import copy
import sqlite3
from dataclasses import replace
from datetime import datetime

import pytest

from app.audit import record_explanation
from app.generator import generate_dataset
from app.models import Review, ReviewDecision
from app.registry_version import current_version
from app.replay import replay
from app.rules import RULES
from app import sql_repository
from app.sql_repository import SqliteRepository, StoreError

CLOCK = lambda: datetime(2026, 12, 11, 9, 30, 15, 123456)  # noqa: E731


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _old_rules():
    """The registry as it might have been: Velocity weighted 10 points higher."""
    old = copy.deepcopy(RULES)
    old["velocity"] = replace(old["velocity"], weight=old["velocity"].weight + 10)
    return old


def _flagged(repo):
    return next(a for a in (repo.get_assessment(t.transaction_id) for t in repo.list_transactions()) if repo.is_flagged(a.transaction_id))


def _audit_count(path) -> int:
    db = sqlite3.connect(path)
    try:
        return db.execute("SELECT COUNT(*) FROM audit_records").fetchone()[0]
    finally:
        db.close()


def test_reopen_keeps_everything(tmp_path, dataset):
    path = str(tmp_path / "finshield.db")
    built = SqliteRepository(*dataset, path=path, clock=CLOCK)
    flagged = _flagged(built)
    built.save_review(Review(transaction_id=flagged.transaction_id, decision=ReviewDecision.FALSE_POSITIVE, note="known merchant", reviewed_at=CLOCK()))
    record_explanation(built, flagged, "template")
    expected = {
        "transactions": built.list_transactions(),
        "assessments": [built.get_assessment(t.transaction_id) for t in built.list_transactions()],
        "profiles": built.list_profiles(),
        "reviews": built.list_reviews(),
        "audit": built.list_audit(flagged.transaction_id),
        "version": built.registry_version,
        "threshold": built.review_threshold,
    }
    records = _audit_count(path)

    reopened = SqliteRepository.open(path, clock=CLOCK)
    assert reopened.list_transactions() == expected["transactions"]
    assert [reopened.get_assessment(t.transaction_id) for t in reopened.list_transactions()] == expected["assessments"]
    assert reopened.list_profiles() == expected["profiles"]
    assert reopened.list_reviews() == expected["reviews"]
    assert reopened.list_audit(flagged.transaction_id) == expected["audit"]
    assert reopened.registry_version == expected["version"]
    assert reopened.review_threshold == expected["threshold"]
    # Opening writes nothing: no decision is recorded twice.
    assert _audit_count(path) == records


def test_from_generated_builds_once_then_opens(tmp_path):
    path = str(tmp_path / "finshield.db")
    first = SqliteRepository.from_generated(path=path)
    flagged = _flagged(first)
    first.save_review(Review(transaction_id=flagged.transaction_id, decision=ReviewDecision.CONFIRMED, reviewed_at=CLOCK()))
    records = _audit_count(path)

    second = SqliteRepository.from_generated(path=path)
    assert second.get_review(flagged.transaction_id) == first.get_review(flagged.transaction_id)
    assert _audit_count(path) == records


def test_reopened_store_keeps_old_decisions_and_replay_shows_the_change(tmp_path, dataset):
    path = str(tmp_path / "finshield.db")
    old_rules = _old_rules()
    built = SqliteRepository(*dataset, rules=old_rules, path=path, clock=CLOCK)
    old_version = built.registry_version
    velocity = next(
        a for a in (built.get_assessment(t.transaction_id) for t in built.list_transactions())
        if any(f.rule == "velocity" for f in a.flags)
    )

    reopened = SqliteRepository.open(path, clock=CLOCK)  # with the current rules
    assert old_version.version_id != current_version().version_id
    # The stored decision stands, with the version it was made with.
    assert reopened.registry_version.version_id == old_version.version_id
    assert reopened.get_assessment(velocity.transaction_id) == velocity

    result = replay(reopened.list_audit(velocity.transaction_id)[0], reopened)
    assert not result.same_registry
    assert result.score_changed and result.differs
    assert result.registry_changes  # the old snapshot was kept, so the change is named


def test_building_into_an_existing_store_is_refused(tmp_path, dataset):
    path = str(tmp_path / "finshield.db")
    SqliteRepository(*dataset, path=path, clock=CLOCK)
    records = _audit_count(path)
    with pytest.raises(StoreError, match="already holds"):
        SqliteRepository(*dataset, path=path, clock=CLOCK)
    assert _audit_count(path) == records


def test_a_failed_build_leaves_no_partial_store(tmp_path, dataset, monkeypatch):
    path = str(tmp_path / "finshield.db")

    def fail(record):
        raise OSError("disk full")

    # The audit records are the build's last write: everything before it is in.
    monkeypatch.setattr(sql_repository, "_audit_row", fail)
    with pytest.raises(OSError, match="disk full"):
        SqliteRepository(*dataset, path=path, clock=CLOCK)
    monkeypatch.undo()
    assert not SqliteRepository.holds_store(path)
    # So the next start builds cleanly.
    assert SqliteRepository.from_generated(path=path).list_transactions()


def test_an_older_store_gets_a_clear_error(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE transactions (transaction_id TEXT PRIMARY KEY)")
    db.commit()
    db.close()
    with pytest.raises(StoreError, match="older FinShield.*Move the file aside"):
        SqliteRepository.open(path)
    with pytest.raises(StoreError, match="older FinShield"):
        SqliteRepository.from_generated(path=path)


def test_open_needs_a_file(tmp_path):
    with pytest.raises(StoreError):
        SqliteRepository.open(str(tmp_path / "missing.db"))
    with pytest.raises(StoreError):
        SqliteRepository.open(":memory:")
