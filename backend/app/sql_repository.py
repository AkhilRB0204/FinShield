"""``TransactionRepository`` backed by SQL, using SQLite from the standard library.

Seven tables, one row per thing they describe:

- ``customers``: one row per customer profile.
- ``transactions``: one row per transaction, indexed by customer and time.
- ``assessments``: one row per transaction, holding its risk score and level.
- ``flags``: one row per indicator that fired on a transaction, in the order the
  detector reported them.
- ``reviews``: one row per reviewed transaction, holding the analyst's current
  decision. The only table whose rows change after the store is built.
- ``registry_versions`` and ``audit_records``: the audit trail, append-only.
  Triggers refuse ``UPDATE`` and ``DELETE`` on both.

Scores are computed once by the detection engine when the store is built, then
stored. Nothing here scores, rounds or re-derives a number: SQLite stores floats
as 8-byte IEEE doubles, so a score read back is the score the engine produced.

The queries use only portable SQL (joins, ``WHERE``, ``ORDER BY``, ``LIMIT`` and
placeholders), so a Postgres-backed store would change the connection and the
placeholder style, not the queries' logic.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional

from .audit import audit_record, utc_now
from .detection import assess_all
from .generator import generate_dataset
from .registry_version import RegistryVersion, current_version
from .models import (
    AuditFlag,
    AuditRecord,
    Category,
    FraudFlag,
    Review,
    ReviewDecision,
    RiskAssessment,
    RiskLevel,
    Transaction,
    UserProfile,
)
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig

_SCHEMA = """
CREATE TABLE customers (
    user_id            TEXT PRIMARY KEY,
    home_city          TEXT NOT NULL,
    home_state         TEXT NOT NULL,
    home_latitude      REAL NOT NULL,
    home_longitude     REAL NOT NULL,
    avg_amount         REAL NOT NULL,
    std_amount         REAL NOT NULL,
    typical_categories TEXT NOT NULL,  -- JSON array of category values
    active_hour_start  INTEGER NOT NULL,
    active_hour_end    INTEGER NOT NULL,
    position           INTEGER NOT NULL  -- the order profiles were supplied in
);

CREATE TABLE transactions (
    transaction_id TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL REFERENCES customers (user_id),
    amount         REAL NOT NULL CHECK (amount > 0),
    merchant       TEXT NOT NULL,
    category       TEXT NOT NULL,
    timestamp      TEXT NOT NULL,  -- ISO 8601, so text order is time order
    city           TEXT NOT NULL,
    state          TEXT NOT NULL,
    latitude       REAL NOT NULL,
    longitude      REAL NOT NULL,
    is_fraud       INTEGER NOT NULL  -- evaluation ground truth; never displayed
);
CREATE INDEX transactions_by_time ON transactions (timestamp, transaction_id);
CREATE INDEX transactions_by_customer ON transactions (user_id, timestamp, transaction_id);

CREATE TABLE assessments (
    transaction_id TEXT PRIMARY KEY REFERENCES transactions (transaction_id),
    risk_score     REAL NOT NULL,
    risk_level     TEXT NOT NULL
);
CREATE INDEX assessments_by_score ON assessments (risk_score);

CREATE TABLE flags (
    transaction_id TEXT NOT NULL REFERENCES transactions (transaction_id),
    position       INTEGER NOT NULL,
    rule           TEXT NOT NULL,
    severity       REAL NOT NULL,
    weight         REAL NOT NULL,
    detail         TEXT NOT NULL,
    PRIMARY KEY (transaction_id, position)
);
CREATE INDEX flags_by_rule ON flags (rule);

CREATE TABLE reviews (
    transaction_id TEXT PRIMARY KEY REFERENCES transactions (transaction_id),
    decision       TEXT NOT NULL CHECK (decision IN ('confirmed', 'false_positive')),
    note           TEXT NOT NULL,
    reviewed_at    TEXT NOT NULL  -- ISO 8601, naive UTC
);
CREATE INDEX reviews_by_time ON reviews (reviewed_at, transaction_id);

-- The audit trail. Append-only: the triggers below refuse UPDATE and DELETE.
CREATE TABLE registry_versions (
    version_id TEXT PRIMARY KEY,
    snapshot   TEXT NOT NULL  -- JSON: everything in the registry that can change a decision
);

CREATE TABLE audit_records (
    sequence           INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id     TEXT NOT NULL REFERENCES transactions (transaction_id),
    recorded_at        TEXT NOT NULL,  -- ISO 8601, naive UTC
    registry_version   TEXT NOT NULL REFERENCES registry_versions (version_id),
    registry_label     TEXT NOT NULL,
    review_threshold   REAL NOT NULL,
    risk_score         REAL NOT NULL,
    risk_level         TEXT NOT NULL,
    flags              TEXT NOT NULL,  -- JSON list of {rule, severity, weight, points, detail}, in order
    explanation_source TEXT CHECK (explanation_source IN ('model', 'template'))
);
CREATE INDEX audit_by_transaction ON audit_records (transaction_id, sequence);

CREATE TRIGGER audit_records_no_update BEFORE UPDATE ON audit_records
BEGIN SELECT RAISE(ABORT, 'audit records are append-only'); END;
CREATE TRIGGER audit_records_no_delete BEFORE DELETE ON audit_records
BEGIN SELECT RAISE(ABORT, 'audit records are append-only'); END;
CREATE TRIGGER registry_versions_no_update BEFORE UPDATE ON registry_versions
BEGIN SELECT RAISE(ABORT, 'registry versions are append-only'); END;
CREATE TRIGGER registry_versions_no_delete BEFORE DELETE ON registry_versions
BEGIN SELECT RAISE(ABORT, 'registry versions are append-only'); END;
"""

_TRANSACTION_COLUMNS = (
    "t.transaction_id, t.user_id, t.amount, t.merchant, t.category, t.timestamp, "
    "t.city, t.state, t.latitude, t.longitude, t.is_fraud"
)


class SqliteRepository:
    """``TransactionRepository`` over a SQLite database.

    ``path`` defaults to an in-memory database, which suits the generated demo
    dataset: it is rebuilt on every start, so there is nothing to persist. A file
    path works too.
    """

    def __init__(
        self,
        profiles: Iterable[UserProfile],
        transactions: Iterable[Transaction],
        rules: Mapping[str, RuleConfig] = RULES,
        review_threshold: float = REVIEW_THRESHOLD,
        path: str = ":memory:",
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.review_threshold = review_threshold
        self.rules = rules
        self._clock = clock
        self.registry_version = current_version(rules, review_threshold)
        # FastAPI runs sync routes on a thread pool, so one connection is shared
        # across threads and every use of it holds this lock.
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA foreign_keys = ON")

        profiles = list(profiles)
        chronological = sorted(transactions, key=lambda t: (t.timestamp, t.transaction_id))
        assessments = assess_all(chronological, profiles, rules)
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)
            self._db.executemany(
                "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        p.user_id, p.home_city, p.home_state, p.home_latitude, p.home_longitude,
                        p.avg_amount, p.std_amount, json.dumps([c.value for c in p.typical_categories]),
                        p.active_hour_start, p.active_hour_end, i,
                    )
                    for i, p in enumerate(profiles)
                ],
            )
            self._db.executemany(
                "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        t.transaction_id, t.user_id, t.amount, t.merchant, t.category.value,
                        t.timestamp.isoformat(timespec="microseconds"), t.city, t.state, t.latitude, t.longitude, int(t.is_fraud),
                    )
                    for t in chronological
                ],
            )
            self._db.executemany(
                "INSERT INTO assessments VALUES (?, ?, ?)",
                [(a.transaction_id, a.risk_score, a.risk_level.value) for a in assessments],
            )
            self._db.executemany(
                "INSERT INTO flags VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (a.transaction_id, i, f.rule, f.severity, f.weight, f.detail)
                    for a in assessments
                    for i, f in enumerate(a.flags)
                ],
            )
        self.save_registry_version(self.registry_version)
        scored_at = self.now()
        with self._lock, self._db:
            self._db.executemany(
                f"INSERT INTO audit_records ({_AUDIT_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    _audit_row(audit_record(a, self.registry_version, review_threshold, scored_at))
                    for a in assessments
                ],
            )

    @classmethod
    def from_generated(cls, path: str = ":memory:", **kwargs) -> "SqliteRepository":
        """Build a store from the synthetic generator. ``kwargs`` go to
        ``generate_dataset``."""
        profiles, transactions = generate_dataset(**kwargs)
        return cls(profiles, transactions, path=path)

    # --- Reads ---------------------------------------------------------------

    def _rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    def list_profiles(self) -> list[UserProfile]:
        rows = self._rows("SELECT * FROM customers ORDER BY position")
        return [_profile(r) for r in rows]

    def get_profile(self, user_id: str) -> Optional[UserProfile]:
        rows = self._rows("SELECT * FROM customers WHERE user_id = ?", (user_id,))
        return _profile(rows[0]) if rows else None

    def get_user_transactions(self, user_id: str) -> list[Transaction]:
        """This user's transactions, oldest first."""
        rows = self._rows(
            f"SELECT {_TRANSACTION_COLUMNS} FROM transactions t "
            "WHERE t.user_id = ? ORDER BY t.timestamp, t.transaction_id",
            (user_id,),
        )
        return [_transaction(r) for r in rows]

    def list_transactions(
        self,
        user_id: Optional[str] = None,
        flagged_only: bool = False,
        limit: Optional[int] = None,
    ) -> list[Transaction]:
        """Transactions newest first. ``limit`` of ``None`` returns all matches."""
        if limit is not None and limit <= 0:
            return []
        sql = [f"SELECT {_TRANSACTION_COLUMNS} FROM transactions t"]
        where: list[str] = []
        params: list = []
        if flagged_only:
            sql.append("JOIN assessments a ON a.transaction_id = t.transaction_id")
            where.append("a.risk_score >= ?")
            params.append(self.review_threshold)
        if user_id is not None:
            where.append("t.user_id = ?")
            params.append(user_id)
        if where:
            sql.append("WHERE " + " AND ".join(where))
        sql.append("ORDER BY t.timestamp DESC, t.transaction_id DESC")
        if limit is not None:
            sql.append("LIMIT ?")
            params.append(limit)
        return [_transaction(r) for r in self._rows(" ".join(sql), tuple(params))]

    def get_transaction(self, transaction_id: str) -> Optional[Transaction]:
        rows = self._rows(
            f"SELECT {_TRANSACTION_COLUMNS} FROM transactions t WHERE t.transaction_id = ?",
            (transaction_id,),
        )
        return _transaction(rows[0]) if rows else None

    def get_assessment(self, transaction_id: str) -> Optional[RiskAssessment]:
        with self._lock:
            head = self._db.execute(
                "SELECT risk_score, risk_level FROM assessments WHERE transaction_id = ?",
                (transaction_id,),
            ).fetchone()
            if head is None:
                return None
            flags = self._db.execute(
                "SELECT rule, severity, weight, detail FROM flags "
                "WHERE transaction_id = ? ORDER BY position",
                (transaction_id,),
            ).fetchall()
        return RiskAssessment(
            transaction_id=transaction_id,
            risk_score=head[0],
            risk_level=RiskLevel(head[1]),
            flags=[FraudFlag(rule=r, severity=s, weight=w, detail=d) for r, s, w, d in flags],
        )

    def is_flagged(self, transaction_id: str) -> bool:
        rows = self._rows(
            "SELECT 1 FROM assessments WHERE transaction_id = ? AND risk_score >= ?",
            (transaction_id, self.review_threshold),
        )
        return bool(rows)

    # --- Reviews -------------------------------------------------------------

    def save_review(self, review: Review) -> Review:
        try:
            with self._lock, self._db:
                self._db.execute(
                    "INSERT INTO reviews (transaction_id, decision, note, reviewed_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (transaction_id) DO UPDATE SET "
                    "decision = excluded.decision, note = excluded.note, reviewed_at = excluded.reviewed_at",
                    (
                        review.transaction_id, review.decision.value, review.note,
                        review.reviewed_at.isoformat(timespec="microseconds"),
                    ),
                )
        except sqlite3.IntegrityError:
            raise KeyError(review.transaction_id) from None
        return review.model_copy()

    def get_review(self, transaction_id: str) -> Optional[Review]:
        rows = self._rows(f"SELECT {_REVIEW_COLUMNS} FROM reviews WHERE transaction_id = ?", (transaction_id,))
        return _review(rows[0]) if rows else None

    def list_reviews(self) -> list[Review]:
        rows = self._rows(f"SELECT {_REVIEW_COLUMNS} FROM reviews ORDER BY reviewed_at DESC, transaction_id DESC")
        return [_review(r) for r in rows]

    # --- Audit trail (append-only) --------------------------------------------

    def now(self) -> datetime:
        return self._clock()

    def append_audit(self, record: AuditRecord) -> AuditRecord:
        try:
            with self._lock, self._db:
                cursor = self._db.execute(
                    f"INSERT INTO audit_records ({_AUDIT_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    _audit_row(record),
                )
                sequence = cursor.lastrowid
        except sqlite3.IntegrityError:
            raise KeyError(record.transaction_id) from None
        return record.model_copy(update={"sequence": sequence})

    def list_audit(self, transaction_id: str) -> list[AuditRecord]:
        rows = self._rows(
            f"SELECT sequence, {_AUDIT_INSERT_COLUMNS} FROM audit_records WHERE transaction_id = ? ORDER BY sequence",
            (transaction_id,),
        )
        return [_audit(r) for r in rows]

    def save_registry_version(self, version: RegistryVersion) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO registry_versions (version_id, snapshot) VALUES (?, ?) ON CONFLICT (version_id) DO NOTHING",
                (version.version_id, json.dumps(version.snapshot, sort_keys=True)),
            )

    def get_registry_snapshot(self, version_id: str) -> Optional[dict[str, Any]]:
        rows = self._rows("SELECT snapshot FROM registry_versions WHERE version_id = ?", (version_id,))
        return json.loads(rows[0][0]) if rows else None


_AUDIT_INSERT_COLUMNS = (
    "transaction_id, recorded_at, registry_version, registry_label, review_threshold, "
    "risk_score, risk_level, flags, explanation_source"
)


def _audit_row(record: AuditRecord) -> tuple:
    return (
        record.transaction_id,
        record.recorded_at.isoformat(timespec="microseconds"),
        record.registry_version,
        record.registry_label,
        record.review_threshold,
        record.risk_score,
        record.risk_level.value,
        # JSON writes floats with repr, which reads back to the identical double.
        json.dumps([f.model_dump() for f in record.flags]),
        record.explanation_source,
    )


def _audit(row: tuple) -> AuditRecord:
    return AuditRecord(
        sequence=row[0],
        transaction_id=row[1],
        recorded_at=datetime.fromisoformat(row[2]),
        registry_version=row[3],
        registry_label=row[4],
        review_threshold=row[5],
        risk_score=row[6],
        risk_level=RiskLevel(row[7]),
        flags=tuple(AuditFlag(**f) for f in json.loads(row[8])),
        explanation_source=row[9],
    )


_REVIEW_COLUMNS = "transaction_id, decision, note, reviewed_at"


def _review(row: tuple) -> Review:
    return Review(
        transaction_id=row[0],
        decision=ReviewDecision(row[1]),
        note=row[2],
        reviewed_at=datetime.fromisoformat(row[3]),
    )


def _profile(row: tuple) -> UserProfile:
    return UserProfile(
        user_id=row[0],
        home_city=row[1],
        home_state=row[2],
        home_latitude=row[3],
        home_longitude=row[4],
        avg_amount=row[5],
        std_amount=row[6],
        typical_categories=[Category(c) for c in json.loads(row[7])],
        active_hour_start=row[8],
        active_hour_end=row[9],
    )


def _transaction(row: tuple) -> Transaction:
    return Transaction(
        transaction_id=row[0],
        user_id=row[1],
        amount=row[2],
        merchant=row[3],
        category=Category(row[4]),
        timestamp=datetime.fromisoformat(row[5]),
        city=row[6],
        state=row[7],
        latitude=row[8],
        longitude=row[9],
        is_fraud=bool(row[10]),
    )
