"""Rule versioning, the append-only audit trail, and replay."""

from __future__ import annotations

import copy
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main as api
from app import registry_version as rv
from app import rules as registry_module
from app.audit import record_explanation
from app.generator import generate_dataset
from app.models import RiskLevel
from app.replay import main as replay_main
from app.replay import registry_changes, replay
from app.repository import InMemoryRepository, TransactionRepository
from app.rules import RULES, with_weights
from app.sql_repository import SqliteRepository
from tests.keys import AUTH_HEADERS

CLOCK = lambda: datetime(2026, 12, 11, 9, 30, 15, 123456)  # noqa: E731
BACKEND = Path(__file__).resolve().parents[1]

# Relative to the registry under test, never to v1.0: the tuning agent runs this
# suite with proposed weights applied, and must not see a failure for that alone.
CURRENT_LABEL = lambda: rv.label_for(rv.version_id())  # noqa: E731
VELOCITY_WEIGHT = lambda: f"{RULES['velocity'].weight:g}"  # noqa: E731
# An "old" Velocity weight that always differs from the current one.
OLD_WEIGHT = lambda: RULES["velocity"].weight + 10  # noqa: E731


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


def _stores(dataset, rules=RULES):
    return InMemoryRepository(*dataset, rules=rules, clock=CLOCK), SqliteRepository(*dataset, rules=rules, clock=CLOCK)


def _old_velocity_rules(**changes):
    """A registry as it might have been: Velocity configured differently."""
    old = copy.deepcopy(RULES)
    cfg = old["velocity"]
    old["velocity"] = replace(cfg, weight=changes.get("weight", cfg.weight), params={**cfg.params, **changes.get("params", {})})
    return old


# --- The version id ----------------------------------------------------------------------------


def test_version_id_is_stable():
    base = rv.version_id()
    assert rv.version_id() == base
    assert rv.version_id(copy.deepcopy(RULES)) == base
    assert rv.version_id(with_weights({})) == base
    assert len(base) == rv.ID_LENGTH and int(base, 16) >= 0


def test_version_id_is_the_same_in_another_process():
    out = subprocess.run(
        # The child applies the same in-memory overrides as this session (tests/conftest.py).
        [sys.executable, "-c", "import tests.conftest; from app.registry_version import version_id; print(version_id())"],
        cwd=BACKEND, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert out == rv.version_id()


def test_every_weight_change_changes_the_id():
    base = rv.version_id()
    ids = set()
    for name, cfg in RULES.items():
        for delta in (1, -1, 0.5, 1e-9):
            changed = rv.version_id(with_weights({name: cfg.weight + delta}))
            assert changed != base, (name, delta)
            ids.add(changed)
    assert len(ids) == len(RULES) * 4  # every change gives its own id


def test_params_corroboration_rule_set_and_settings_change_the_id(monkeypatch):
    base = rv.version_id()
    assert rv.version_id(_old_velocity_rules(params={"threshold": 3})) != base
    assert rv.version_id(_old_velocity_rules(params={"new_param": 1})) != base
    curve = copy.deepcopy(RULES)
    curve["amount_anomaly"].params["severity_curve"][0][1] += 0.01
    assert rv.version_id(curve) != base
    flipped = {**RULES, "velocity": replace(RULES["velocity"], corroborates=not RULES["velocity"].corroborates)}
    assert rv.version_id(flipped) != base
    assert rv.version_id({k: v for k, v in RULES.items() if k != "velocity"}) != base
    assert rv.version_id(review_threshold=registry_module.REVIEW_THRESHOLD + 1) != base

    seen = {base}
    for name, value in [
        ("MAX_SCORE", 99.0), ("UNCORROBORATED_MAX_SCORE", 40.0), ("COMPOUND_BONUS_PER_FLAG", 0.1),
        ("COMPOUND_MIN_FLAGS", 4), ("COMPOUND_MAX_MULTIPLIER", 1.5),
    ]:
        with monkeypatch.context() as m:
            m.setattr(registry_module, name, value)
            seen.add(rv.version_id())
    with monkeypatch.context() as m:
        m.setattr(rv, "LEVEL_MIN_SCORES", ((RiskLevel.CRITICAL, 80), (RiskLevel.HIGH, 50), (RiskLevel.MEDIUM, 25)))
        seen.add(rv.version_id())
    assert len(seen) == 7


def test_wording_order_and_number_types_do_not_change_the_id():
    base = rv.version_id()
    reworded = {n: replace(c, label=c.label + " (renamed)", description="Different words.") for n, c in RULES.items()}
    assert rv.version_id(reworded) == base
    assert rv.version_id(dict(reversed(list(RULES.items())))) == base
    as_ints = {n: replace(c, weight=int(c.weight)) if c.weight == int(c.weight) else c for n, c in RULES.items()}
    assert rv.version_id(as_ints) == base
    reordered_params = {n: replace(c, params=dict(reversed(list(c.params.items())))) for n, c in RULES.items()}
    assert rv.version_id(reordered_params) == base


# --- The changelog ---------------------------------------------------------------------------


CHANGELOG = """# Changelog

## v1.0 (2026-01-02)

Version id: `0123456789abcdef`

What changed: first.

## v1.1 (2026-02-03)

Version id: `fedcba9876543210`

What changed: velocity.
"""


def test_changelog_parses_into_labels():
    entries = rv.parse_changelog(CHANGELOG)
    assert [(e.label, e.date.isoformat(), e.version_id) for e in entries] == [
        ("v1.0", "2026-01-02", "0123456789abcdef"),
        ("v1.1", "2026-02-03", "fedcba9876543210"),
    ]
    assert rv._next_label(entries) == "v1.2"


@pytest.mark.parametrize(
    "text, message",
    [
        ("## v1.0 (2026-01-02)\n\nNo id here.\n", "exactly one"),
        ("## v1.0 (2026-01-02)\nVersion id: `0123456789abcdef`\nVersion id: `0123456789abcdee`\n", "exactly one"),
        (CHANGELOG + "\n## v1.1 (2026-03-01)\n\nVersion id: `1111111111111111`\n", "repeats label v1.1"),
        (CHANGELOG + "\n## v1.2 (2026-03-01)\n\nVersion id: `0123456789abcdef`\n", "repeats version id"),
    ],
)
def test_bad_changelogs_are_refused(text, message):
    with pytest.raises(rv.ChangelogError, match=message):
        rv.parse_changelog(text)


def test_the_committed_changelog_is_well_formed():
    entries = rv.parse_changelog(rv.CHANGELOG_PATH.read_text(encoding="utf-8"))
    assert entries and entries[0].label == "v1.0"


def test_label_lookup_and_the_check_command(tmp_path, capsys):
    path = tmp_path / "changelog.md"
    path.write_text(CHANGELOG)
    assert rv.label_for("fedcba9876543210", path) == "v1.1"
    assert rv.label_for("not-a-version", path) == rv.UNRELEASED

    # The current registry is not in this changelog: the check fails and offers an entry.
    assert rv.main(["--check", "--changelog", str(path)]) == 1
    assert f"Version id: `{rv.version_id()}`" in capsys.readouterr().out
    recorded = tmp_path / "recorded.md"
    recorded.write_text(CHANGELOG + f"\n## v1.2 (2026-04-01)\n\nVersion id: `{rv.version_id()}`\n")
    assert rv.main(["--check", "--changelog", str(recorded)]) == 0
    assert "Label: v1.2" in capsys.readouterr().out


# --- Storage, with parity --------------------------------------------------------------------------


def test_both_stores_satisfy_the_protocol(dataset):
    for store in _stores(dataset):
        assert isinstance(store, TransactionRepository)


def test_every_transaction_is_recorded_identically_by_both_stores(dataset):
    mem, sql = _stores(dataset)
    ids = [t.transaction_id for t in mem.list_transactions()]
    sequences = []
    for tid in ids:
        trail = mem.list_audit(tid)
        assert trail == sql.list_audit(tid)
        assert len(trail) == 1
        record, assessment = trail[0], mem.get_assessment(tid)
        assert record.registry_version == mem.registry_version.version_id == rv.version_id()
        assert record.recorded_at == CLOCK()
        assert record.explanation_source is None
        # The decision exactly as scored: score, level, flags and points.
        assert (record.risk_score, record.risk_level) == (assessment.risk_score, assessment.risk_level)
        assert [(f.rule, f.severity, f.weight, f.points, f.detail) for f in record.flags] == [
            (f.rule, f.severity, f.weight, f.points, f.detail) for f in assessment.flags
        ]
        sequences.append(record.sequence)
    assert sorted(sequences) == list(range(1, len(ids) + 1))
    vid = mem.registry_version.version_id
    assert mem.get_registry_snapshot(vid) == sql.get_registry_snapshot(vid) == rv.registry_snapshot()
    assert mem.get_registry_snapshot("missing") is None and sql.get_registry_snapshot("missing") is None


def test_appending_agrees_across_stores(dataset):
    mem, sql = _stores(dataset)
    tid = mem.list_transactions(flagged_only=True)[0].transaction_id
    for source in ("template", "model", "template"):
        a = record_explanation(mem, mem.get_assessment(tid), source)
        b = record_explanation(sql, sql.get_assessment(tid), source)
        assert a == b and a is not None
    # The same decision with the same source again: nothing new.
    assert record_explanation(mem, mem.get_assessment(tid), "template") is None
    assert record_explanation(sql, sql.get_assessment(tid), "template") is None
    assert mem.list_audit(tid) == sql.list_audit(tid)
    assert [r.explanation_source for r in sql.list_audit(tid)] == [None, "template", "model", "template"]
    for store in (mem, sql):
        with pytest.raises(KeyError):
            store.append_audit(store.list_audit(tid)[0].model_copy(update={"transaction_id": "txn_999999"}))
        assert store.list_audit("txn_999999") == []


def test_saving_a_known_version_changes_nothing(dataset):
    for store in _stores(dataset):
        vid = store.registry_version.version_id
        clash = rv.RegistryVersion(vid, "v9.9", {"something": "else"})
        store.save_registry_version(clash)
        assert store.get_registry_snapshot(vid) == rv.registry_snapshot()


# --- Append-only ---------------------------------------------------------------------------------


def test_the_stores_offer_no_way_to_change_or_remove_a_record(dataset):
    for store in (*_stores(dataset), TransactionRepository):
        names = [n for n in dir(store) if not n.startswith("_")]
        assert not [n for n in names if any(w in n for w in ("update", "delete", "remove", "edit", "replace"))]


def test_records_are_frozen(dataset):
    mem, _ = _stores(dataset)
    tid = mem.list_transactions(flagged_only=True)[0].transaction_id
    record = mem.list_audit(tid)[0]
    with pytest.raises(ValidationError):
        record.risk_score = 0.0
    with pytest.raises(ValidationError):
        record.flags[0].points = 0.0
    with pytest.raises(AttributeError):
        record.flags.append(record.flags[0])
    assert mem.list_audit(tid)[0] == record


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE audit_records SET risk_score = 0",
        "DELETE FROM audit_records",
        "UPDATE registry_versions SET snapshot = '{}'",
        "DELETE FROM registry_versions",
    ],
)
def test_the_database_refuses_changes_to_audit_tables(dataset, sql):
    _, store = _stores(dataset)
    tid = store.list_transactions(flagged_only=True)[0].transaction_id
    before = store.list_audit(tid)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with store._db:
            store._db.execute(sql)
    assert store.list_audit(tid) == before


# --- The API ---------------------------------------------------------------------------------------


@pytest.fixture
def client():
    api.app.dependency_overrides.clear()
    yield TestClient(api.app, raise_server_exceptions=False, headers=AUTH_HEADERS)
    api.app.dependency_overrides.clear()


def _with_repo(repo):
    api.app.dependency_overrides[api.get_repository] = lambda: repo


def test_audit_routes_are_read_only():
    audit_routes = [r for r in api.app.routes if "audit" in getattr(r, "path", "")]
    assert audit_routes
    assert all(r.methods == {"GET"} for r in audit_routes)


@pytest.mark.parametrize("method", ["put", "patch", "delete", "post"])
def test_audit_records_cannot_be_changed_through_the_api(client, dataset, method):
    repo = InMemoryRepository(*dataset, clock=CLOCK)
    _with_repo(repo)
    tid = repo.list_transactions(flagged_only=True)[0].transaction_id
    before = client.get(f"/audit/{tid}").json()
    body = {"risk_score": 0, "records": []}
    response = getattr(client, method)(f"/audit/{tid}", **({} if method == "delete" else {"json": body}))
    assert response.status_code == 405
    assert client.get(f"/audit/{tid}").json() == before


def test_audit_endpoint(client, dataset):
    repo = SqliteRepository(*dataset, clock=CLOCK)
    _with_repo(repo)
    tid = repo.list_transactions(flagged_only=True)[0].transaction_id

    # Showing an explanation appends a record once; a repeat view adds nothing.
    client.get(f"/transactions/{tid}")
    client.get(f"/transactions/{tid}")
    audit = client.get(f"/audit/{tid}").json()
    assert [r["explanation_source"] for r in audit["records"]] == [None, "template"]
    first = audit["records"][0]
    assert first["rules_version"] == CURRENT_LABEL() and first["rules_version_id"] == rv.version_id()
    assert first["risk_score"] == repo.get_assessment(tid).risk_score
    assert audit["replay"]["differs"] is False
    assert audit["replay"]["registry_changes"] == []
    assert audit["replay"]["summary"] == "The current rules make the same decision."
    text = str(audit)
    assert not any(rule in text for rule in RULES if "_" in rule)

    assert client.get("/audit/txn_999999").status_code == 404


def test_detail_reports_the_rules_version(client, dataset):
    repo = InMemoryRepository(*dataset, clock=CLOCK)
    _with_repo(repo)
    tid = repo.list_transactions(flagged_only=True)[0].transaction_id
    version = client.get(f"/transactions/{tid}", params={"explanation": False}).json()["rules_version"]
    assert version["scored_with"] == version["current"] == CURRENT_LABEL()
    assert version["rescored_differently"] is False
    assert version["current_risk_score"] == repo.get_assessment(tid).risk_score


# --- Replay --------------------------------------------------------------------------------------


def _fired(repo, rule):
    for txn in repo.list_transactions(flagged_only=True):
        if any(f.rule == rule for f in repo.get_assessment(txn.transaction_id).flags):
            return txn.transaction_id
    raise AssertionError(f"no flagged transaction where {rule} fired")


def test_replay_with_unchanged_rules_matches_exactly(dataset):
    repo = InMemoryRepository(*dataset, clock=CLOCK)
    for txn in repo.list_transactions(flagged_only=True)[:100]:
        result = replay(repo.list_audit(txn.transaction_id)[0], repo)
        assert not result.differs and result.same_registry
        assert result.current.risk_score == result.original.risk_score
        assert all(i.status == "unchanged" for i in result.indicators)


def test_replay_finds_a_weight_change(dataset):
    old = InMemoryRepository(*dataset, rules=_old_velocity_rules(weight=OLD_WEIGHT()), clock=CLOCK)
    tid = _fired(old, "velocity")
    result = replay(old.list_audit(tid)[0], old)

    assert not result.same_registry and result.differs and result.score_changed
    assert result.original.registry_label == rv.label_for(result.original.registry_version)
    assert [(c.rule, c.setting, c.before, c.after) for c in result.registry_changes] == [("velocity", "Weight", f"{OLD_WEIGHT():g}", VELOCITY_WEIGHT())]
    by_rule = {i.rule: i for i in result.indicators}
    assert by_rule["velocity"].status == "changed"
    assert (by_rule["velocity"].original_weight, by_rule["velocity"].current_weight) == (OLD_WEIGHT(), RULES["velocity"].weight)
    assert all(i.status == "unchanged" for r, i in by_rule.items() if r != "velocity")
    assert "because the rules changed" in result.explain_difference()


def test_replay_finds_a_rule_that_now_fires(dataset):
    # Velocity's old threshold was so high it never fired.
    old = InMemoryRepository(*dataset, rules=_old_velocity_rules(params={"threshold": 1000}), clock=CLOCK)
    current = InMemoryRepository(*dataset, clock=CLOCK)
    tid = _fired(current, "velocity")
    result = replay(old.list_audit(tid)[0], old)
    by_rule = {i.rule: i for i in result.indicators}
    assert by_rule["velocity"].status == "now fires"
    assert by_rule["velocity"].original_points is None and by_rule["velocity"].current_points > 0
    assert [(c.rule, c.setting, c.before, c.after) for c in result.registry_changes] == [
        ("velocity", "Threshold", "1000", str(RULES["velocity"].params["threshold"]))
    ]


def test_replay_finds_a_rule_that_no_longer_fires(dataset):
    old = InMemoryRepository(*dataset, clock=CLOCK)
    tid = _fired(old, "velocity")
    stricter = _old_velocity_rules(params={"threshold": 1000})
    result = replay(old.list_audit(tid)[0], old, rules=stricter)
    assert {i.rule: i.status for i in result.indicators}["velocity"] == "no longer fires"


def test_replay_with_the_same_registry_but_a_different_score_blames_the_code(dataset):
    repo = InMemoryRepository(*dataset, clock=CLOCK)
    tid = _fired(repo, "velocity")
    tampered = repo.list_audit(tid)[0].model_copy(update={"risk_score": 1.0})
    result = replay(tampered, repo)
    assert result.same_registry and result.differs and result.registry_changes == ()
    assert "rule code" in result.explain_difference()


def test_replay_without_the_original_snapshot(dataset):
    repo = InMemoryRepository(*dataset, clock=CLOCK)
    tid = _fired(repo, "velocity")
    unknown = repo.list_audit(tid)[0].model_copy(update={"registry_version": "0000000000000000", "risk_score": 1.0})
    result = replay(unknown, repo)
    assert result.registry_changes is None
    assert "no copy of the original version" in result.explain_difference()


def test_registry_changes_covers_settings_and_added_or_removed_rules():
    before = rv.registry_snapshot()
    after = copy.deepcopy(before)
    after["review_threshold"] = 35.0
    after["level_min_scores"]["high"] = 55.0
    after["rules"]["brand_new"] = after["rules"].pop("round_amount")
    changes = {(c.rule, c.setting, c.before, c.after) for c in registry_changes(before, after)}
    assert changes == {
        ("brand_new", "Rule", "not in the registry", "added"),
        ("round_amount", "Rule", "in the registry", "removed"),
        (None, "Review threshold", "30", "35"),
        (None, "Lowest high score", "50", "55"),
    }
    assert registry_changes(before, copy.deepcopy(before)) == []


def test_detail_and_audit_show_a_changed_decision(client, dataset):
    old = InMemoryRepository(*dataset, rules=_old_velocity_rules(weight=OLD_WEIGHT()), clock=CLOCK)
    _with_repo(old)
    tid = _fired(old, "velocity")
    version = client.get(f"/transactions/{tid}", params={"explanation": False}).json()["rules_version"]
    assert version["scored_with"] == rv.label_for(version["scored_with_id"]) and version["current"] == CURRENT_LABEL()
    assert version["scored_with_id"] != version["current_id"]
    assert version["rescored_differently"] is True
    assert version["current_risk_score"] != old.get_assessment(tid).risk_score

    replayed = client.get(f"/audit/{tid}").json()["replay"]
    assert replayed["registry_changes"] == [{"indicator": "Velocity", "setting": "Weight", "before": f"{OLD_WEIGHT():g}", "after": VELOCITY_WEIGHT()}]
    assert {i["indicator"]: i["status"] for i in replayed["indicators"]}["Velocity"] == "changed"


def test_replay_command(dataset, capsys):
    old = InMemoryRepository(*dataset, rules=_old_velocity_rules(weight=OLD_WEIGHT()), clock=CLOCK)
    tid = _fired(old, "velocity")
    assert replay_main(["--transaction", tid.removeprefix("txn_")], repo=old) == 0
    out = capsys.readouterr().out
    assert "Original decision" in out and "Current rules" in out
    assert f"Velocity: Weight: {OLD_WEIGHT():g} -> {VELOCITY_WEIGHT()}" in out
    assert "<- changed" in out
    assert not any(rule in out for rule in RULES if "_" in rule)
    assert replay_main(["--transaction", "txn_999999"], repo=old) == 1
