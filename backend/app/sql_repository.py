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
import logging
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from .audit import audit_record, utc_now
from .enrichment import enrich_destinations
from .memdebug import mem_step
from .detection import assess_all
from .generator import generate_dataset
from .registry_version import UNRELEASED, RegistryVersion, current_version, label_for
from .models import (
    Case,
    Confirmation,
    ConfirmationStatus,
    LabelSource,
    CaseStatus,
    CaseSummary,
    AuditFlag,
    AuditRecord,
    Category,
    FraudFlag,
    Review,
    ReviewDecision,
    RiskAssessment,
    RiskLevel,
    Transaction,
    TransactionKind,
    UserProfile,
)
from .rules import REVIEW_THRESHOLD, RULES, RuleConfig

logger = logging.getLogger(__name__)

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
    is_fraud       INTEGER NOT NULL, -- evaluation ground truth; never displayed
    kind           TEXT NOT NULL DEFAULT 'payment' CHECK (kind IN ('payment', 'transfer', 'cash_out')),
    counterparty   TEXT,             -- the account paid, when known
    destination_first_seen INTEGER   -- set by enrichment before scoring; NULL when not computed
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
    explanation_source TEXT CHECK (explanation_source IN ('model', 'template')),
    destination_first_seen INTEGER  -- the enrichment input the decision was made with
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
""" + "\n"

# Labels: one current label per transaction and source (an analyst's review, a
# customer's answer). Replaced the one-review-per-transaction table; ``open``
# moves an older store's reviews across as analyst labels.
_REVIEWS_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    transaction_id TEXT NOT NULL REFERENCES transactions (transaction_id),
    source         TEXT NOT NULL CHECK (source IN ('analyst', 'customer')),
    decision       TEXT NOT NULL CHECK (decision IN ('confirmed', 'false_positive')),
    note           TEXT NOT NULL,
    reviewed_at    TEXT NOT NULL,  -- ISO 8601, naive UTC
    PRIMARY KEY (transaction_id, source)
);
CREATE INDEX IF NOT EXISTS reviews_by_time ON reviews (reviewed_at, transaction_id, source);
"""

# Investigation cases and customer confirmations. Added after the first stores
# were written, so they are created when missing (``open``) rather than
# required: an older store gains them.
_CASES_SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    case_id           TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL REFERENCES customers (user_id),
    transaction_ids   TEXT NOT NULL,  -- JSON list, oldest first
    first_activity_at TEXT NOT NULL,  -- ISO 8601, naive UTC
    last_activity_at  TEXT NOT NULL,
    window_hours      REAL NOT NULL,
    status            TEXT NOT NULL
        CHECK (status IN ('open', 'under_review', 'closed_fraud', 'closed_legitimate')),
    summary           TEXT,           -- JSON CaseSummary, or NULL
    closed_at         TEXT,
    close_note        TEXT NOT NULL,
    escalated_at      TEXT
);
CREATE INDEX IF NOT EXISTS cases_by_activity ON cases (last_activity_at, case_id);

CREATE TABLE IF NOT EXISTS confirmations (
    confirmation_id TEXT PRIMARY KEY,
    transaction_id  TEXT NOT NULL UNIQUE REFERENCES transactions (transaction_id),
    user_id         TEXT NOT NULL REFERENCES customers (user_id),
    message         TEXT NOT NULL,
    created_at      TEXT NOT NULL,  -- ISO 8601, naive UTC
    expires_at      TEXT NOT NULL,
    status          TEXT NOT NULL
        CHECK (status IN ('pending', 'customer_confirmed', 'customer_denied', 'expired')),
    answered_at     TEXT
);
CREATE INDEX IF NOT EXISTS confirmations_by_user ON confirmations (user_id, created_at);
"""
_SCHEMA += _REVIEWS_SCHEMA + _CASES_SCHEMA


def _migrate(db: sqlite3.Connection) -> None:
    """Bring an older store up to the current tables, keeping its data."""
    review_columns = {r[1] for r in db.execute("PRAGMA table_info(reviews)")}
    if "source" not in review_columns:
        db.executescript(
            "BEGIN;"
            "ALTER TABLE reviews RENAME TO reviews_before_sources;"
            "DROP INDEX IF EXISTS reviews_by_time;"
            + _REVIEWS_SCHEMA
            + "INSERT INTO reviews (transaction_id, source, decision, note, reviewed_at) "
            "SELECT transaction_id, 'analyst', decision, note, reviewed_at FROM reviews_before_sources;"
            "DROP TABLE reviews_before_sources;"
            "COMMIT;"
        )
    db.executescript(_CASES_SCHEMA)
    # Enrichment fields, added after the first stores: older rows keep NULL (not computed).
    for table in ("transactions", "audit_records"):
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if columns and "destination_first_seen" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN destination_first_seen INTEGER")
            db.commit()
    case_columns = {r[1] for r in db.execute("PRAGMA table_info(cases)")}
    if "escalated_at" not in case_columns:
        db.execute("ALTER TABLE cases ADD COLUMN escalated_at TEXT")
        db.commit()

_TRANSACTION_COLUMNS = (
    "t.transaction_id, t.user_id, t.amount, t.merchant, t.category, t.timestamp, "
    "t.city, t.state, t.latitude, t.longitude, t.is_fraud, t.kind, t.counterparty, t.destination_first_seen"
)


# Columns added after the first stores were written: a file without them is older.
_REQUIRED_TRANSACTION_COLUMNS = frozenset({"kind", "counterparty"})


class StoreError(RuntimeError):
    """A database file that cannot be used as asked, with the reason and what to do."""


# The tables a store has had since the audit trail was added. A file without them
# was made by an older FinShield, and its decisions have no recorded rule version.
_REQUIRED_TABLES = frozenset({
    "customers", "transactions", "assessments", "flags", "reviews", "registry_versions", "audit_records",
})


class SqliteRepository:
    """``TransactionRepository`` over a SQLite database.

    ``path`` defaults to an in-memory database, which suits the generated demo
    dataset: it is rebuilt on every start. A file path keeps the store across
    restarts: ``from_generated`` builds it the first time and opens it after that
    (see ``open``), so its decisions, reviews and audit trail survive.

    Constructing one builds a new store and refuses a file that already holds
    one, so two datasets are never mixed. The build is one transaction: a store
    is either complete or absent, never half-written.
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
        self._connect(path, rules, clock)
        if self._tables():
            self._db.close()
            raise StoreError(
                f"{path} already holds a database. Open an existing FinShield store with "
                "SqliteRepository.open, or move the file aside to build a new one."
            )
        self.review_threshold = review_threshold
        self.registry_version = current_version(rules, review_threshold)

        profiles = list(profiles)
        # Enrichment runs before scoring: bank-wide facts become fields on each transaction.
        with mem_step("sqlite: enrichment"):
            chronological = enrich_destinations(transactions)
        with mem_step("sqlite: scoring"):
            assessments = assess_all(chronological, profiles, rules)
        scored_at = self.now()
        try:
            self._build(profiles, chronological, assessments, scored_at)
        except BaseException:
            self._db.rollback()
            self._db.close()
            raise

    def _connect(self, path: str, rules: Mapping[str, RuleConfig], clock: Callable[[], datetime]) -> None:
        self.path = path
        # The registry for labels and replay: always the current one. A reopened
        # store's decisions keep the version recorded with them (``registry_version``).
        self.rules = rules
        self._clock = clock
        # FastAPI runs sync routes on a thread pool, so one connection is shared
        # across threads and every use of it holds this lock.
        self._lock = threading.Lock()
        # Customer histories, read once (see ``get_user_transactions``). Two
        # threads may both read one before it is kept; they read the same rows.
        self._histories: dict[str, tuple[Transaction, ...]] = {}
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA foreign_keys = ON")

    def _tables(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    def _build(self, profiles: list[UserProfile], chronological: list[Transaction], assessments, scored_at: datetime) -> None:
        """Schema and data in a single transaction: SQLite's DDL is transactional,
        so a failure anywhere leaves the file as it was. Each step is measured
        when MEM_DEBUG is set (``app.memdebug``)."""
        with self._lock:
            # executescript commits anything pending, then runs the script; the
            # BEGIN keeps its transaction open for the inserts below.
            with mem_step("sqlite: schema"):
                self._db.executescript("BEGIN;\n" + _SCHEMA)
            with mem_step("sqlite: bulk insert customers"):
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
            with mem_step("sqlite: bulk insert transactions"):
                self._db.executemany(
                    "INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            t.transaction_id, t.user_id, t.amount, t.merchant, t.category.value,
                            t.timestamp.isoformat(timespec="microseconds"), t.city, t.state, t.latitude, t.longitude,
                            int(t.is_fraud), t.kind.value, t.counterparty, _bool_or_none(t.destination_first_seen),
                        )
                        for t in chronological
                    ],
                )
            with mem_step("sqlite: bulk insert assessments and flags"):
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
            self._db.execute(
                "INSERT INTO registry_versions (version_id, snapshot) VALUES (?, ?)",
                (self.registry_version.version_id, json.dumps(self.registry_version.snapshot, sort_keys=True)),
            )
            with mem_step("sqlite: audit writes"):
                self._db.executemany(
                    f"INSERT INTO audit_records ({_AUDIT_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        _audit_row(audit_record(a, self.registry_version, self.review_threshold, scored_at,
                                                destination_first_seen=t.destination_first_seen))
                        for a, t in zip(assessments, chronological)
                    ],
                )
            with mem_step("sqlite: commit"):
                self._db.commit()

    @classmethod
    def open(
        cls, path: str, rules: Mapping[str, RuleConfig] = RULES, clock: Callable[[], datetime] = utc_now
    ) -> "SqliteRepository":
        """Open a store that a previous run built in ``path``, as it is: nothing is
        re-scored. Its decisions stand as they were made, so ``registry_version``
        and ``review_threshold`` are the ones recorded with them, even when the
        current rules differ; replay and the transaction page show what the
        current rules would decide instead."""
        if path == ":memory:" or not Path(path).is_file():
            raise StoreError(f"There is no database file at {path}.")
        self = cls.__new__(cls)
        self._connect(path, rules, clock)
        try:
            tables = self._tables()
            if "transactions" not in tables:
                raise StoreError(f"{path} does not hold a FinShield store.")
            missing = _REQUIRED_TABLES - tables
            columns = {r[1] for r in self._rows("PRAGMA table_info(transactions)")}
            missing |= {f"transactions.{c}" for c in _REQUIRED_TRANSACTION_COLUMNS - columns}
            if missing:
                raise StoreError(
                    f"{path} was made by an older FinShield, without {', '.join(sorted(missing))}: its decisions have "
                    "no recorded rule version. Move the file aside and a new store will be built in its place."
                )
            first = self._rows(
                "SELECT a.registry_version, a.registry_label, a.review_threshold, v.snapshot FROM audit_records a "
                "JOIN registry_versions v ON v.version_id = a.registry_version ORDER BY a.sequence LIMIT 1"
            )
            if not first:
                raise StoreError(f"{path} holds no recorded decisions. Move the file aside to build a new store.")
            with self._lock, mem_step("sqlite: migration"):
                _migrate(self._db)
        except BaseException:
            self._db.close()
            raise
        version_id, recorded_label, threshold, snapshot = first[0]
        label = label_for(version_id)
        self.registry_version = RegistryVersion(
            version_id, recorded_label if label == UNRELEASED else label, json.loads(snapshot)
        )
        self.review_threshold = threshold
        current = current_version(rules)
        if current.version_id != version_id:
            logger.info(
                "Opened %s: its decisions were made with rules %s (%s); the current rules are %s (%s). "
                "Replay shows what would change.",
                path, self.registry_version.label, version_id, current.label, current.version_id,
            )
        return self

    @staticmethod
    def holds_store(path: str) -> bool:
        """Whether ``path`` is a file with FinShield's tables in it."""
        if path == ":memory:" or not Path(path).is_file():
            return False
        db = sqlite3.connect(path)
        try:
            return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'transactions'").fetchone())
        finally:
            db.close()

    @classmethod
    def from_generated(cls, path: str = ":memory:", **kwargs) -> "SqliteRepository":
        """The store at ``path``: opened as it is when a previous run built it there,
        otherwise built from the synthetic generator (``kwargs`` go to
        ``generate_dataset``)."""
        if cls.holds_store(path):
            return cls.open(path)
        with mem_step("sqlite: generate dataset"):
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
        """This user's transactions, oldest first.

        Every POST /analyze reads one customer's whole history, and building
        a few hundred ``Transaction`` objects from rows was most of the time each
        check took. Stored transactions never change once the store is built
        (only reviews and the audit trail are written later), so each customer's
        history is read once and kept. Callers get a new list each time, as before.
        """
        cached = self._histories.get(user_id)
        if cached is None:
            rows = self._rows(
                f"SELECT {_TRANSACTION_COLUMNS} FROM transactions t "
                "WHERE t.user_id = ? ORDER BY t.timestamp, t.transaction_id",
                (user_id,),
            )
            cached = tuple(_transaction(r) for r in rows)
            # Only customers who have transactions, so lookups of unknown ids
            # cannot grow the cache.
            if cached:
                self._histories[user_id] = cached
        return list(cached)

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
                    f"INSERT INTO reviews ({_REVIEW_COLUMNS}) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (transaction_id, source) DO UPDATE SET "
                    "decision = excluded.decision, note = excluded.note, reviewed_at = excluded.reviewed_at",
                    (
                        review.transaction_id, review.decision.value, review.note,
                        review.reviewed_at.isoformat(timespec="microseconds"), review.source,
                    ),
                )
        except sqlite3.IntegrityError:
            raise KeyError(review.transaction_id) from None
        return review.model_copy()

    def get_review(self, transaction_id: str, source: LabelSource = "analyst") -> Optional[Review]:
        rows = self._rows(
            f"SELECT {_REVIEW_COLUMNS} FROM reviews WHERE transaction_id = ? AND source = ?", (transaction_id, source)
        )
        return _review(rows[0]) if rows else None

    def list_reviews(self, source: Optional[LabelSource] = None) -> list[Review]:
        where, params = ("WHERE source = ? ", (source,)) if source is not None else ("", ())
        rows = self._rows(
            f"SELECT {_REVIEW_COLUMNS} FROM reviews {where}ORDER BY reviewed_at DESC, transaction_id DESC, source DESC",
            params,
        )
        return [_review(r) for r in rows]

    # --- Confirmations ---------------------------------------------------------

    def add_confirmation(self, confirmation: Confirmation) -> Confirmation:
        try:
            with self._lock, self._db:
                self._db.execute(
                    f"INSERT INTO confirmations ({_CONFIRMATION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (confirmation_id) DO NOTHING",
                    _confirmation_row(confirmation),
                )
        except sqlite3.IntegrityError:
            raise KeyError(confirmation.transaction_id) from None
        stored = self.get_confirmation(confirmation.confirmation_id)
        assert stored is not None
        return stored

    def get_confirmation(self, confirmation_id: str) -> Optional[Confirmation]:
        rows = self._rows(
            f"SELECT {_CONFIRMATION_COLUMNS} FROM confirmations WHERE confirmation_id = ?", (confirmation_id,)
        )
        return _confirmation(rows[0]) if rows else None

    def list_confirmations(self, user_id: Optional[str] = None) -> list[Confirmation]:
        where, params = ("WHERE user_id = ? ", (user_id,)) if user_id is not None else ("", ())
        rows = self._rows(
            f"SELECT {_CONFIRMATION_COLUMNS} FROM confirmations {where}"
            "ORDER BY created_at DESC, confirmation_id DESC",
            params,
        )
        return [_confirmation(r) for r in rows]

    def settle_confirmation(
        self, confirmation_id: str, status: ConfirmationStatus, at: Optional[datetime]
    ) -> Optional[Confirmation]:
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE confirmations SET status = ?, answered_at = ? WHERE confirmation_id = ? AND status = 'pending'",
                (status.value, _iso(at), confirmation_id),
            )
            settled = cursor.rowcount == 1
        return self.get_confirmation(confirmation_id) if settled else None

    # --- Cases ---------------------------------------------------------------

    def add_case(self, case: Case) -> Case:
        try:
            with self._lock, self._db:
                self._db.execute(
                    f"INSERT INTO cases ({_CASE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (case_id) DO NOTHING",
                    _case_row(case),
                )
        except sqlite3.IntegrityError:
            raise KeyError(case.user_id) from None
        stored = self.get_case(case.case_id)
        assert stored is not None
        return stored

    def save_case(self, case: Case) -> Case:
        row = _case_row(case)
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE cases SET user_id = ?, transaction_ids = ?, first_activity_at = ?, last_activity_at = ?, "
                "window_hours = ?, status = ?, summary = ?, closed_at = ?, close_note = ?, escalated_at = ? "
                "WHERE case_id = ?",
                (*row[1:], row[0]),
            )
            if cursor.rowcount == 0:
                raise KeyError(case.case_id)
        return case.model_copy(deep=True)

    def get_case(self, case_id: str) -> Optional[Case]:
        rows = self._rows(f"SELECT {_CASE_COLUMNS} FROM cases WHERE case_id = ?", (case_id,))
        return _case(rows[0]) if rows else None

    def list_cases(self) -> list[Case]:
        rows = self._rows(f"SELECT {_CASE_COLUMNS} FROM cases ORDER BY last_activity_at DESC, case_id DESC")
        return [_case(r) for r in rows]

    # --- Audit trail (append-only) --------------------------------------------

    def now(self) -> datetime:
        return self._clock()

    def append_audit(self, record: AuditRecord) -> AuditRecord:
        try:
            with self._lock, self._db:
                cursor = self._db.execute(
                    f"INSERT INTO audit_records ({_AUDIT_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
    "risk_score, risk_level, flags, explanation_source, destination_first_seen"
)


def _bool_or_none(value: Optional[bool]) -> Optional[int]:
    return None if value is None else int(value)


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
        _bool_or_none(record.destination_first_seen),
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
        destination_first_seen=None if row[10] is None else bool(row[10]),
    )


_REVIEW_COLUMNS = "transaction_id, decision, note, reviewed_at, source"

_CONFIRMATION_COLUMNS = (
    "confirmation_id, transaction_id, user_id, message, created_at, expires_at, status, answered_at"
)


def _confirmation_row(c: Confirmation) -> tuple:
    return (
        c.confirmation_id, c.transaction_id, c.user_id, c.message,
        _iso(c.created_at), _iso(c.expires_at), c.status.value, _iso(c.answered_at),
    )


def _confirmation(row: tuple) -> Confirmation:
    return Confirmation(
        confirmation_id=row[0],
        transaction_id=row[1],
        user_id=row[2],
        message=row[3],
        created_at=datetime.fromisoformat(row[4]),
        expires_at=datetime.fromisoformat(row[5]),
        status=ConfirmationStatus(row[6]),
        answered_at=datetime.fromisoformat(row[7]) if row[7] is not None else None,
    )

_CASE_COLUMNS = (
    "case_id, user_id, transaction_ids, first_activity_at, last_activity_at, "
    "window_hours, status, summary, closed_at, close_note, escalated_at"
)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat(timespec="microseconds") if value is not None else None


def _case_row(case: Case) -> tuple:
    return (
        case.case_id,
        case.user_id,
        json.dumps(list(case.transaction_ids)),
        _iso(case.first_activity_at),
        _iso(case.last_activity_at),
        case.window_hours,
        case.status.value,
        case.summary.model_dump_json() if case.summary is not None else None,
        _iso(case.closed_at),
        case.close_note,
        _iso(case.escalated_at),
    )


def _case(row: tuple) -> Case:
    return Case(
        case_id=row[0],
        user_id=row[1],
        transaction_ids=tuple(json.loads(row[2])),
        first_activity_at=datetime.fromisoformat(row[3]),
        last_activity_at=datetime.fromisoformat(row[4]),
        window_hours=row[5],
        status=CaseStatus(row[6]),
        summary=CaseSummary.model_validate_json(row[7]) if row[7] is not None else None,
        closed_at=datetime.fromisoformat(row[8]) if row[8] is not None else None,
        close_note=row[9],
        escalated_at=datetime.fromisoformat(row[10]) if row[10] is not None else None,
    )


def _review(row: tuple) -> Review:
    return Review(
        transaction_id=row[0],
        decision=ReviewDecision(row[1]),
        note=row[2],
        reviewed_at=datetime.fromisoformat(row[3]),
        source=row[4],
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
        kind=TransactionKind(row[11]),
        counterparty=row[12],
        destination_first_seen=None if row[13] is None else bool(row[13]),
    )
