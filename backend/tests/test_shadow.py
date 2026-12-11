"""Shadow mode: a proposed registry scored alongside the live one, never deciding."""

from __future__ import annotations

import json
import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import main as api
from app import shadow as shadow_module
from app.detection import assess_all
from app.generator import generate_dataset
from app.repository import InMemoryRepository
from app.rules import REVIEW_THRESHOLD, RULES, with_weights
from app.shadow import (
    ShadowMode,
    ShadowRegistryError,
    ShadowSetting,
    load_shadow_registry,
    responsible_rules,
    shadow_from_env,
)
from app.shadow_report import main as report_main
from app.sql_repository import SqliteRepository
from app.tuning_agent import proposal_record
from tests.keys import AUTH_HEADERS

CLOCK = lambda: datetime(2026, 12, 11, 9, 30, 15, 123456)  # noqa: E731

# Relative to the registry under test (the tuning agent runs this suite with its
# proposed weights applied): Velocity 10 lower and Geographic anomaly 10 higher.
VELOCITY = lambda: RULES["velocity"].weight  # noqa: E731
GEO = lambda: RULES["geographic_anomaly"].weight  # noqa: E731
PROPOSED = lambda: {"velocity": max(VELOCITY() - 10, 0.0), "geographic_anomaly": min(GEO() + 10, 100.0)}  # noqa: E731
# A proposal that changes a lot of decisions, so "identical" is a real claim.
HALVED = lambda: {n: c.weight / 2 for n, c in RULES.items()}  # noqa: E731


@pytest.fixture(scope="module")
def dataset():
    return generate_dataset(seed=42)


@pytest.fixture(scope="module")
def repo(dataset):
    return SqliteRepository(*dataset, clock=CLOCK)


def _write(tmp_path, data, name="proposal.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _mode(tmp_path, weights, name="proposal.json"):
    return ShadowMode(load_shadow_registry(_write(tmp_path, {"weights": weights}, name)))


# --- Loading a proposal ------------------------------------------------------------------------


def _agent_result(changes, accepted=True, base=None):
    return {
        "candidate": None if changes is None else {"changes": changes, "reasons": {}, "source": "search"},
        "accepted": accepted,
        "threshold": 30.0,
        "current_weights": base if base is not None else {n: c.weight for n, c in RULES.items()},
    }


def test_loads_the_tuning_agents_proposal(tmp_path):
    path = _write(tmp_path, proposal_record(_agent_result(PROPOSED())))
    reg = load_shadow_registry(path)
    assert reg.rules["velocity"].weight == PROPOSED()["velocity"]
    assert reg.rules["geographic_anomaly"].weight == PROPOSED()["geographic_anomaly"]
    assert all(reg.rules[n].weight == RULES[n].weight for n in RULES if n not in PROPOSED())
    assert reg.changes == {n: (RULES[n].weight, w) for n, w in PROPOSED().items()}
    assert reg.accepted is True and reg.stale == ()
    assert reg.threshold == REVIEW_THRESHOLD
    # The live registry is untouched.
    assert RULES["velocity"].weight == VELOCITY()


def test_plain_weight_formats(tmp_path):
    a = load_shadow_registry(_write(tmp_path, {"weights": {"velocity": 5}, "threshold": 40}, "a.json"))
    b = load_shadow_registry(_write(tmp_path, {"velocity": 5}, "b.json"))
    assert a.rules["velocity"].weight == b.rules["velocity"].weight == 5
    assert a.threshold == 40 and b.threshold == 30
    assert a.version.version_id != b.version.version_id


def test_a_stale_proposal_is_noted(tmp_path):
    base = {n: c.weight for n, c in RULES.items()}
    base["round_amount"] += 1
    reg = load_shadow_registry(_write(tmp_path, proposal_record(_agent_result(PROPOSED(), base=base))))
    assert reg.stale == ("round_amount",)


@pytest.mark.parametrize(
    "data, message",
    [
        ({"weights": {"no_such_rule": 10}}, "does not have"),
        ({"weights": {"velocity": 101}}, "outside"),
        ({"weights": {"velocity": -1}}, "outside"),
        ({"weights": {"velocity": True}}, "finite number"),
        ({"weights": {"velocity": "10"}}, "finite number"),
        ({"weights": {"velocity": 10}, "threshold": 0}, "threshold"),
        ({"weights": [1, 2]}, "JSON object"),
        ([1, 2], "JSON object"),
        ({"weights": {}}, "nothing different"),
    ],
)
def test_bad_proposals_are_refused(tmp_path, data, message):
    with pytest.raises(ShadowRegistryError, match=message):
        load_shadow_registry(_write(tmp_path, data))


def test_an_agent_proposal_with_no_candidate_is_refused(tmp_path):
    with pytest.raises(ShadowRegistryError, match="nothing different"):
        load_shadow_registry(_write(tmp_path, proposal_record(_agent_result(None, accepted=False))))


def test_missing_and_unreadable_files(tmp_path):
    with pytest.raises(ShadowRegistryError, match="no proposal file"):
        load_shadow_registry(tmp_path / "missing.json")
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ShadowRegistryError, match="Could not read"):
        load_shadow_registry(tmp_path / "bad.json")


def test_off_by_default_and_a_bad_file_leaves_it_off(tmp_path):
    assert shadow_from_env({}).mode is None
    assert not shadow_from_env({}).requested
    assert shadow_from_env({"SHADOW_REGISTRY": "  "}).mode is None
    broken = shadow_from_env({"SHADOW_REGISTRY": str(tmp_path / "missing.json")})
    assert broken.mode is None and broken.requested and "no proposal file" in broken.problem
    on = shadow_from_env({"SHADOW_REGISTRY": str(_write(tmp_path, {"weights": PROPOSED()}))})
    assert on.mode is not None


# --- Scoring and storing -----------------------------------------------------------------------


def test_shadow_scores_match_scoring_the_store_with_the_proposal(tmp_path, repo, dataset):
    mode = _mode(tmp_path, PROPOSED())
    records = mode.score_store(repo)
    profiles, transactions = dataset
    expected = {a.transaction_id: a for a in assess_all(transactions, profiles, with_weights(PROPOSED()))}
    assert len(records) == len(transactions)
    for r in records:
        assert r.shadow == expected[r.transaction_id]
        assert r.live == repo.get_assessment(r.transaction_id)
        # Linked to the audit record of the live decision.
        assert r.audit_sequence == repo.list_audit(r.transaction_id)[0].sequence
        assert r.live_version == repo.registry_version.version_id
        assert r.shadow_version == mode.registry.version.version_id


def test_scoring_the_shadow_writes_nothing_to_the_live_store(tmp_path, dataset):
    store = SqliteRepository(*dataset, clock=CLOCK)
    ids = [t.transaction_id for t in store.list_transactions(limit=None)]
    before = ([store.get_assessment(i) for i in ids], [store.list_audit(i) for i in ids], store.list_reviews())
    mode = _mode(tmp_path, HALVED())
    mode.score_store(store)
    mode.summary(store, seeds=())
    after = ([store.get_assessment(i) for i in ids], [store.list_audit(i) for i in ids], store.list_reviews())
    assert before == after


def test_summary_counts_and_examples(tmp_path, repo):
    mode = _mode(tmp_path, PROPOSED())
    records = mode.score_store(repo)
    s = mode.summary(repo, examples=3, seeds=())
    live_only = [r for r in records if r.live_flagged and not r.shadow_flagged]
    shadow_only = [r for r in records if r.shadow_flagged and not r.live_flagged]
    assert s.transactions_compared == len(records)
    assert s.flagged_by_live_only == len(live_only)
    assert s.flagged_by_shadow_only == len(shadow_only)
    assert s.decisions_changed == len(live_only) + len(shadow_only)
    assert s.flagged_by_both == sum(r.live_flagged and r.shadow_flagged for r in records)
    assert s.flagged_by_both + s.flagged_by_live_only == sum(repo.is_flagged(r.transaction_id) for r in records)
    assert len(s.live_only_examples) == min(3, len(live_only))
    for example in s.live_only_examples:
        record = next(r for r in live_only if r.transaction_id == example.transaction_id)
        assert example.live_risk_score == record.live.risk_score
        assert example.shadow_risk_score == record.shadow.risk_score
        assert [c.indicator for c in example.responsible] == [RULES[n].label for n, _, _ in responsible_rules(record)]
        assert example.audit_sequence == repo.list_audit(record.transaction_id)[0].sequence
    # Only the changed weights can be responsible.
    labels = {RULES[n].label for n in PROPOSED()}
    assert {r.indicator for r in s.responsible} <= labels
    assert {c.indicator for c in s.weight_changes} == labels


def test_halving_every_weight_changes_decisions_and_names_the_rules(tmp_path, repo):
    s = _mode(tmp_path, HALVED()).summary(repo, examples=2, seeds=())
    assert s.flagged_by_live_only > 0 and s.flagged_by_shadow_only == 0
    assert s.responsible and all(r.flagged_by_live_only > 0 for r in s.responsible)
    assert all(e.responsible for e in s.live_only_examples)


def test_recall_and_false_positives_for_both(tmp_path, repo):
    from app.evaluate import evaluate, generated_datasets

    s = _mode(tmp_path, HALVED()).summary(repo, examples=0, seeds=(42, 7))
    served, seeded = s.evaluation
    data = generated_datasets((42, 7))
    live, shadow = evaluate(datasets=data), evaluate(with_weights(HALVED()), datasets=data)
    assert (seeded.live.episodes_caught, seeded.live.false_positives) == (live.episodes_caught, live.false_positives)
    assert (seeded.shadow.episodes_caught, seeded.shadow.false_positives) == (shadow.episodes_caught, shadow.false_positives)
    # The served dataset is seed 42.
    only42 = evaluate(datasets=generated_datasets((42,)))
    assert (served.live.episodes, served.live.episodes_caught, served.live.false_positives) == (
        only42.episodes, only42.episodes_caught, only42.false_positives
    )


def test_summary_is_deterministic_and_the_same_for_both_stores(tmp_path, repo, dataset):
    memory = InMemoryRepository(*dataset, clock=CLOCK)
    a = _mode(tmp_path, PROPOSED(), "a.json").summary(repo, seeds=())
    b = _mode(tmp_path, PROPOSED(), "a.json").summary(repo, seeds=())
    c = _mode(tmp_path, PROPOSED(), "a.json").summary(memory, seeds=())
    assert a == b
    assert a.model_dump(exclude={"live_only_examples", "shadow_only_examples"}) == c.model_dump(
        exclude={"live_only_examples", "shadow_only_examples"}
    )
    strip = lambda xs: [e.model_dump(exclude={"audit_sequence"}) for e in xs]  # noqa: E731
    assert strip(a.live_only_examples) == strip(c.live_only_examples)


def test_the_summary_is_readable(tmp_path, repo):
    s = _mode(tmp_path, HALVED()).summary(repo, examples=5, seeds=(42,))
    assert s.live_only_examples
    data = s.model_dump(mode="json")
    for e in data["live_only_examples"] + data["shadow_only_examples"]:
        e.pop("transaction_id")  # a link target; clients show "transaction"
        e.pop("live_risk_level"), e.pop("shadow_risk_level")  # enum values, mapped by clients
    shown = list(_strings(data))
    assert "Transaction" in " ".join(shown)
    assert not [v for v in shown if "fraud" in v.lower()]
    assert not [v for v in shown if re.search(r"\b[a-z]+_[a-z0-9_]+\b", v)]


def _strings(obj):
    """Every string value (not key) in a JSON-like structure."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


# --- The API: identical with shadow mode on or off ---------------------------------------------


@pytest.fixture()
def client():
    api.app.dependency_overrides.clear()
    yield TestClient(api.app, raise_server_exceptions=False, headers=AUTH_HEADERS)
    api.app.dependency_overrides.clear()


def _check_payload(txn):
    return {
        "user_id": txn.user_id,
        "amount": txn.amount,
        "merchant": txn.merchant,
        "category": txn.category.value,
        "timestamp": txn.timestamp.isoformat(),
        "city": txn.city,
        "state": txn.state,
        "latitude": txn.latitude,
        "longitude": txn.longitude,
        "transaction_id": "check_1",
    }


def _live_requests(client, repo):
    flagged = repo.list_transactions(flagged_only=True, limit=None)
    first = flagged[0].transaction_id
    calls = [
        ("GET", "/transactions?limit=500", None),
        ("GET", "/transactions?flagged_only=true&limit=500", None),
        ("GET", f"/transactions/{first}?explanation=false", None),
        ("GET", f"/audit/{first}", None),
        ("GET", "/stats", None),
        ("GET", "/users", None),
        ("GET", "/reviews/stats", None),
    ] + [("POST", "/analyze?explanation=false", _check_payload(t)) for t in flagged[:10]]
    out = []
    for method, url, body in calls:
        response = client.request(method, url, json=body)
        out.append((url, response.status_code, response.content))
    return out


def test_live_responses_are_identical_with_shadow_on_or_off(tmp_path, client, dataset):
    store = SqliteRepository(*dataset, clock=CLOCK)
    mode = _mode(tmp_path, HALVED())
    api.app.dependency_overrides[api.get_repository] = lambda: store

    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting()
    off = _live_requests(client, store)
    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting(mode=mode)
    on = _live_requests(client, store)
    summary = client.get("/shadow/summary?examples=0").json()
    again_on = _live_requests(client, store)
    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting()
    off_again = _live_requests(client, store)

    assert all(status == 200 for _, status, _ in off)
    assert off == on == again_on == off_again
    # The proposal really would decide differently, and shadow mode really ran.
    assert summary["decisions_changed"] > 0
    checks = mode.checks()
    assert len(checks) == 20
    assert any(c.decision_changed for c in checks)
    assert summary["checks_compared"] == 10


def test_a_shadow_failure_never_reaches_the_live_answer(tmp_path, client, repo, monkeypatch):
    mode = _mode(tmp_path, HALVED())
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    payload = _check_payload(repo.list_transactions(flagged_only=True, limit=None)[0])

    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting()
    off = client.post("/analyze?explanation=false", json=payload)

    def broken(*args, **kwargs):
        raise RuntimeError("shadow scoring broke")

    monkeypatch.setattr(mode, "observe", broken)
    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting(mode=mode)
    on = client.post("/analyze?explanation=false", json=payload)
    assert on.status_code == off.status_code == 200
    assert on.content == off.content


def test_summary_route(tmp_path, client, repo):
    api.app.dependency_overrides[api.get_repository] = lambda: repo
    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting()
    off = client.get("/shadow/summary")
    assert off.status_code == 404 and "SHADOW_REGISTRY" in off.json()["detail"]

    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting(problem="There is no proposal file at x.")
    assert client.get("/shadow/summary").status_code == 503

    api.app.dependency_overrides[api.get_shadow] = lambda: ShadowSetting(mode=_mode(tmp_path, PROPOSED()))
    on = client.get("/shadow/summary?examples=2")
    assert on.status_code == 200
    body = on.json()
    assert body["transactions_compared"] == len(repo.list_transactions(limit=None))
    assert [e["data"] for e in body["evaluation"]][0] == "The served dataset"
    assert client.get("/shadow/summary?examples=999").status_code == 422
    # Read-only: no other method.
    assert client.post("/shadow/summary").status_code == 405


def test_default_shadow_setting_is_off(monkeypatch):
    monkeypatch.delenv("SHADOW_REGISTRY", raising=False)
    api._default_shadow.cache_clear()
    try:
        assert api.get_shadow().mode is None
    finally:
        api._default_shadow.cache_clear()


# --- The report --------------------------------------------------------------------------------


def test_report_prints_and_writes_nothing(tmp_path, repo, capsys):
    path = _write(tmp_path, {"weights": HALVED()})
    before = sorted(p.name for p in tmp_path.iterdir())
    assert report_main(["--registry", str(path), "--no-seeds", "--examples", "2"], repo=repo) == 0
    out = capsys.readouterr().out
    assert "Decisions that would change" in out and "Flagged by live only" in out
    assert not re.search(r"\b[a-z]+_[a-z_]+\b", out.replace(path.name, ""))
    assert "fraud" not in out.lower()
    assert sorted(p.name for p in tmp_path.iterdir()) == before

    assert report_main(["--registry", str(path), "--no-seeds", "--json"], repo=repo) == 0
    assert json.loads(capsys.readouterr().out)["decisions_changed"] > 0


def test_report_explains_a_missing_proposal(tmp_path, repo, capsys):
    assert report_main(["--registry", str(tmp_path / "missing.json"), "--no-seeds"], repo=repo) == 1
    assert "no proposal file" in capsys.readouterr().err


def test_tuning_agent_proposal_file_is_written_beside_the_report(tmp_path, monkeypatch):
    from app import tuning_agent

    monkeypatch.setattr(tuning_agent, "run", lambda **kwargs: {
        **_agent_result(PROPOSED()), "mode": "offline search", "held_out_before": None, "held_out_after": None,
    })
    monkeypatch.setattr(tuning_agent, "markdown", lambda result: "# report\n")
    tuning_agent.main(["--output", str(tmp_path / "tuning_proposal.md")])
    reg = load_shadow_registry(tmp_path / "tuning_proposal.json")
    assert reg.rules["velocity"].weight == PROPOSED()["velocity"]
    assert shadow_module.DEFAULT_PROPOSAL_PATH.name == "tuning_proposal.json"
