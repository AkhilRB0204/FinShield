"""The Analyze page's example transactions score as their labels say, for every demo customer.

The examples are built by ``frontend/src/pages/transactionExamples.js``, run here in Node with
the API's own customer, reference and transaction responses, then posted to ``/analyze`` the
way the page posts them. If the engine or the data changes so that an example no longer shows
its behaviour, this fails instead of the page quietly showing something else.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth
from app import main as api
from app.rules import UNCORROBORATED_MAX_SCORE
from tests.keys import TEST_API_KEY

MODULE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "transactionExamples.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is needed to run the frontend's example builder")

SCRIPT = """
import { buildExamples } from %s;
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { today, customers, cities, categories } = JSON.parse(Buffer.concat(chunks).toString());
const [y, m, d] = today.split("-").map(Number);
const now = new Date(Date.UTC(y, m - 1, d, 12, 0, 0));
const out = {};
for (const c of customers) {
  out[c.user.user_id] = buildExamples({ user: c.user, recent: c.recent, cities, categories }, now)
    .map((e) => ({ id: e.id, expected: e.expected, form: e.built.form, description: e.built.description }));
}
process.stdout.write(JSON.stringify(out));
"""


def _body(user_id: str, form: dict, cities: list[dict]) -> dict:
    """What Analyze.jsx's submit sends for a filled form."""
    city = next(c for c in cities if f"{c['city']}, {c['state']}" == form["city"])
    return {
        "user_id": user_id,
        "amount": float(form["amount"]),
        "merchant": form["merchant"].strip(),
        "category": form["category"],
        "timestamp": form["timestamp"],
        "city": city["city"],
        "state": city["state"],
        "latitude": float(form["latitude"]),
        "longitude": float(form["longitude"]),
    }


@pytest.fixture(scope="module")
def scored():
    client = TestClient(api.app)
    users = client.get("/users").json()
    reference = client.get("/reference").json()
    customers = [
        {"user": u, "recent": client.get("/transactions", params={"user_id": u["user_id"], "limit": 1000}).json()}
        for u in users
    ]
    # The UTC date, as the page uses: the generated data ends yesterday in UTC.
    payload = {"today": datetime.now(timezone.utc).date().isoformat(), "customers": customers, **reference}
    run = subprocess.run(
        [NODE, "--input-type=module", "-e", SCRIPT % json.dumps(MODULE.as_uri())],
        input=json.dumps(payload), capture_output=True, text=True, timeout=120, check=True,
    )
    built = json.loads(run.stdout)
    results = {}
    for user_id, examples in built.items():
        for ex in examples:
            response = client.post(
                "/analyze", params={"explanation": "false"},
                json=_body(user_id, ex["form"], reference["cities"]), headers={auth.HEADER: TEST_API_KEY},
            )
            assert response.status_code == 200, (user_id, ex["id"], response.text)
            results[(user_id, ex["id"])] = (ex, response.json()["assessment"])
    return users, results


def _indicators(assessment: dict) -> set[str]:
    return {i.get("label") or i.get("indicator") for i in assessment["indicators"]}


def test_every_example_is_built_for_every_demo_customer(scored):
    users, results = scored
    ids = ["several-signals", "amount-capped", "burst", "one-weak-signal", "ordinary"]
    for u in users:
        assert [i for i in ids if (u["user_id"], i) not in results] == [], u["user_id"]


def test_each_example_scores_at_its_expected_level(scored):
    _, results = scored
    wrong = [
        (user_id, ex_id, ex["expected"], a["risk_level"], a["risk_score"], sorted(_indicators(a)))
        for (user_id, ex_id), (ex, a) in results.items()
        if a["risk_level"] != ex["expected"]
    ]
    assert wrong == []


def test_each_example_shows_the_behaviour_its_label_names(scored):
    _, results = scored
    for (user_id, ex_id), (_, a) in results.items():
        fired = _indicators(a)
        where = (user_id, ex_id, sorted(fired))
        if ex_id == "several-signals":
            assert len(fired) >= 3, where
        elif ex_id == "amount-capped":
            assert "Amount anomaly" in fired and a["risk_score"] <= UNCORROBORATED_MAX_SCORE, where
        elif ex_id == "burst":
            assert {"Velocity", "Micro amount"} <= fired, where
        elif ex_id == "one-weak-signal":
            assert len(fired) == 1, where
        elif ex_id == "ordinary":
            assert fired == set(), where


def test_descriptions_are_one_readable_line(scored):
    _, results = scored
    for (_, _), (ex, _) in results.items():
        text = ex["description"]
        assert "\n" not in text and "_" not in text and "fraud" not in text.lower()
