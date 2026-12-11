"""The load test's requests, importable without Locust.

Locust patches threading with gevent when it is imported, which deadlocks
FastAPI's TestClient; profiling and fingerprint scripts import this instead.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.generator import generate_dataset  # noqa: E402

SEED = 42
SAMPLE = 2000


def analyze_payloads(seed: int = SEED, sample: int = SAMPLE) -> list[dict]:
    """The served dataset's own transactions (seed 42) as new checks: real
    customers and histories, in a seeded order, so every run sends the same."""
    _, transactions = generate_dataset(seed=seed)
    chosen = random.Random(seed).sample(transactions, min(sample, len(transactions)))
    return [
        {
            "user_id": t.user_id,
            "amount": t.amount,
            "merchant": t.merchant,
            "category": t.category.value,
            "timestamp": t.timestamp.isoformat(),
            "city": t.city,
            "state": t.state,
            "latitude": t.latitude,
            "longitude": t.longitude,
            "transaction_id": f"load_{i:05d}",
        }
        for i, t in enumerate(chosen)
    ]


PAYLOADS = analyze_payloads()
