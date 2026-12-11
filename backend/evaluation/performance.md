# API performance: POST /analyze

Measured on 2026-12-11. Every number below was measured on the machine described here, with the commands under "Reproducing". They describe this machine and this setup, not a production deployment.

## Setup

| | |
|---|---|
| Machine | Apple M4, 10 cores, 16 GB, macOS 15.7.4 |
| Runtime | Python 3.13.7, uvicorn 0.34.0, FastAPI 0.115.6, pydantic 2.10.4 |
| Server | one uvicorn worker, no reload, `STORAGE=sqlite` (in memory), `LLM_PROVIDER=none` |
| Load | Locust 2.48.0 (`backend/loadtest/locustfile.py`) on the same machine, no wait between requests |
| Requests | 2,000 of the served dataset's own transactions (seed 42), replayed as new checks in a seeded order |

`LLM_PROVIDER=none` means explanations always come from the deterministic template: no request calls a model or spends a model budget, so the numbers don't depend on Gemini. Each simulated user sends its next request as soon as the last one is answered, so the user count is the number of concurrent clients. Each run lasted 30 seconds with every user started at once. No request failed in any run.

## Results

Latency in milliseconds.

### Before

| Mode | Users | Requests | req/s | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|
| Scoring only (`explanation=false`) | 10 | 25,624 | 859.6 | 10 | 10 | 11 |
| | 50 | 30,027 | 1,005.5 | 49 | 52 | 59 |
| | 100 | 29,999 | 1,006.9 | 99 | 110 | 120 |
| Template explanation (`explanation=true`) | 10 | 29,252 | 981.2 | 10 | 11 | 11 |
| | 50 | 28,862 | 968.2 | 51 | 54 | 55 |
| | 100 | 29,067 | 975.6 | 100 | 110 | 110 |

### After keeping each customer's history (see below)

| Mode | Users | Requests | req/s | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|
| Scoring only (`explanation=false`) | 10 | 82,174 | 2,756.4 | 3 | 4 | 7 |
| | 50 | 101,369 | 3,400.1 | 15 | 16 | 18 |
| | 100 | 97,540 | 3,272.6 | 30 | 35 | 45 |
| Template explanation (`explanation=true`) | 10 | 98,129 | 3,292.0 | 3 | 4 | 5 |
| | 50 | 97,263 | 3,263.0 | 15 | 16 | 17 |
| | 100 | 96,217 | 3,227.5 | 31 | 33 | 34 |

### Reading the numbers

- **One worker saturates at about 1,000 req/s before and about 3,300 after.** Throughput hardly moves between 10 and 100 users while latency grows in proportion to the user count. That pattern means requests are queuing behind a busy server, not being slowed by more work per request.
- **The template explanation costs almost nothing.** Both modes reach the same throughput. The template is built from the flags that have already been computed.
- **The first request after a start is slow.** The first run of each round had a maximum latency of 4,854 ms before the change and 4,777 ms after. The store is built when the first request arrives, so that request waits for the whole dataset to be generated and scored. Every other run's maximum was under 135 ms.
- **Locust ran on the same machine as the server.** It never warned about its own CPU use, but the two compete for the same cores. A separate load machine would give somewhat higher numbers.

## Profile of the scoring path

The scoring path as `/analyze` runs it, profiled with cProfile: read the customer's profile and history from the SQLite store, then `assess`. It ran over the same 2,000 checks.

**Before: 538 µs per check.** The five slowest functions by time spent inside them:

| Function | Time for 2,000 checks | What it is |
|---|---:|---|
| `sqlite3.Cursor.fetchall` | 0.384 s | reading the customer's whole history from SQLite |
| `sql_repository._transaction` | 0.341 s | turning each row into a `Transaction` (450,553 calls) |
| pydantic `validate_python` | 0.276 s | validating each of those `Transaction` objects |
| `enum.__call__` | 0.063 s | converting each row's category to its enum |
| pydantic `BaseModel.__init__` | 0.056 s | constructing each `Transaction` |

`get_user_transactions` accounted for 1.228 s of the 1.443 s profiled, about 85%. Every check rebuilt the customer's entire history, about 225 transactions on average, from database rows. `assess` itself took about 75 µs per check.

**The fix:** the SQL store now reads each customer's history once and keeps it (`SqliteRepository.get_user_transactions`). Stored transactions never change once a store is built; only reviews and the audit trail are written later. Callers still get a new list each time. The in-memory store already worked this way.

**After: 34 µs per check**, 16 times faster. A whole request handled in-process through FastAPI's test client went from 1,434 µs to 945 µs. Most of what remains is the web framework: routing, request validation and serialising the response. The largest remaining item in scoring is `assess` re-sorting the history it is given (about 10 µs of a 945 µs request). It was left alone, because the scoring code did not need to change for this gain.

**Nothing in scoring changed.** Before and after the change:
- `python -m app.evaluate` printed byte-identical output.
- The responses to all 2,000 checks, with and without explanations and from both stores, had identical SHA-256 hashes.
- `tests/test_history_cache.py` checks that kept histories equal fresh reads and the in-memory store, that a history is read from SQL once, that callers can't change a kept history, and that scores and API responses are unchanged.

## Reproducing

```bash
cd backend && source .venv/bin/activate
pip install -r loadtest/requirements.txt

# /analyze needs an API key since these numbers were taken: give the server a
# full key and Locust the same one.
export LOADTEST_API_KEY=local-load-test-key
API_KEYS=$LOADTEST_API_KEY LLM_PROVIDER=none uvicorn app.main:app --port 8001 --log-level warning &
for mode in scoring explained; do
  for users in 10 50 100; do
    locust -f loadtest/locustfile.py --host http://127.0.0.1:8001 --headless \
      --tags $mode -u $users -r $users -t 30s --csv loadtest/results/${mode}_${users} --only-summary
  done
done
kill %1
```

Each run's `loadtest/results/<mode>_<users>_stats.csv` (not committed) holds the request count, requests per second and the latency percentiles reported above, in the "Aggregated" row.
