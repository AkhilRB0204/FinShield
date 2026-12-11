"""Load test for POST /analyze: ``locust -f loadtest/locustfile.py``.

Two modes, chosen with Locust's tags:

- ``--tags scoring``: ``explanation=false``, the scoring path only;
- ``--tags explained``: ``explanation=true`` with the deterministic template.

Run the server with ``LLM_PROVIDER=none`` so explanations never call a model and
no request spends a model budget: the numbers then measure FinShield, not
Gemini. Requests replay the served dataset's own transactions (seed 42) as new
checks, so every customer and history is a real one; the order is seeded, so
two runs send the same requests.

Users wait for nothing between requests: each simulated user is one concurrent
client, and throughput is what the server can sustain at that concurrency.

/analyze needs an API key: start the server with a full key in ``API_KEYS``
and give the same key to Locust in ``LOADTEST_API_KEY``. A demo key would
measure the demo's rate limit, not the server.

    cd backend
    API_KEYS=local-load-test-key LLM_PROVIDER=none uvicorn app.main:app --port 8001 &
    LOADTEST_API_KEY=local-load-test-key locust -f loadtest/locustfile.py --host http://127.0.0.1:8001 \\
        --headless --tags scoring -u 50 -r 50 -t 30s --csv loadtest/results/scoring_50

See ``evaluation/performance.md`` for the numbers and how they were taken.
"""

from __future__ import annotations

import itertools
import os
import sys
from pathlib import Path

from locust import FastHttpUser, constant, tag, task

sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import PAYLOADS  # noqa: E402

_next = itertools.cycle(range(len(PAYLOADS)))
_HEADERS = {"X-API-Key": os.environ.get("LOADTEST_API_KEY", "")}


class AnalyzeUser(FastHttpUser):
    wait_time = constant(0)

    def _post(self, explanation: str, name: str) -> None:
        body = PAYLOADS[next(_next)]
        with self.client.post(f"/analyze?explanation={explanation}", json=body, name=name, headers=_HEADERS, catch_response=True) as r:
            if r.status_code != 200:
                r.failure(f"status {r.status_code}")
            elif explanation == "true" and r.json().get("explanation_source") == "model":
                # A model-written explanation means the server was not started with LLM_PROVIDER=none.
                r.failure("explanation was not the template")

    @tag("scoring")
    @task
    def scoring(self) -> None:
        self._post("false", "POST /analyze (scoring only)")

    @tag("explained")
    @task
    def explained(self) -> None:
        self._post("true", "POST /analyze (template explanation)")
