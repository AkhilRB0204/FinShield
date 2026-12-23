"""Production memory guard: start the API as Render does and check its peak memory.

    python loadtest/memory_guard.py            # from backend/; limit from MEMORY_LIMIT_MB (default 300)

1. Reads ``render.yaml``: the web service's ``startCommand`` and its ``envVars``.
   Values Render keeps secret (``sync: false``) get dummy stand-ins; ``$PORT`` is a
   free local port. The command runs as written (uvicorn, its default single
   worker) from ``rootDir``, so a change to ``render.yaml`` changes what is tested.
2. Waits for ``GET /health`` to answer.
3. Sends a smoke sequence: ``HEAD /``, ``GET /health``, the transaction list and one
   transaction, ``POST /analyze``, ``POST /analyze-message`` and ``GET /cases``.
   Explanations are off (``explanation=false``), so nothing calls a model and CI
   makes no outbound request; the model library is imported at startup either way.
4. After startup and after each step, prints the server's current resident memory
   (``VmRSS``) and its peak since start (``VmHWM``) from ``/proc/<pid>/status``.
5. Exits 1 if the peak exceeds the limit, or if a step fails.

Linux only for the peak (``/proc``). Elsewhere it falls back to ``ps`` and reports
the highest value it saw, which can miss a short spike between samples.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

BACKEND = Path(__file__).resolve().parents[1]
RENDER_YAML = BACKEND.parent / "render.yaml"
DEFAULT_LIMIT_MB = 300
STARTUP_TIMEOUT_S = 120
# Stand-ins for the values Render keeps secret: long enough to pass the key checks,
# and obviously not real.
DUMMY = {
    "API_KEYS": "ci-memory-guard-full-key-0000000000",
    "DEMO_API_KEYS": "ci-memory-guard-demo-key-000000000",
    "GEMINI_API_KEY": "ci-memory-guard-dummy-gemini-key",
}


def render_service(path: Path = RENDER_YAML) -> dict:
    """The first service's rootDir, startCommand and envVars, from the simple
    structure render.yaml uses (no YAML library needed)."""
    root, command, env = None, None, {}
    key: Optional[str] = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        if m := re.match(r"^\s*rootDir:\s*(\S+)", line):
            root = m.group(1)
        elif m := re.match(r"^\s*startCommand:\s*(.+)$", line):
            command = m.group(1).strip()
        elif m := re.match(r"^\s*-\s*key:\s*(\S+)", line):
            key = m.group(1)
            env[key] = None  # secret until a value appears
        elif key and (m := re.match(r"^\s*value:\s*(.+)$", line)):
            env[key] = m.group(1).strip().strip('"').strip("'")
        elif key and re.match(r"^\s*sync:\s*false", line):
            env[key] = None
    if not command:
        raise SystemExit(f"No startCommand in {path}.")
    return {"root": root, "command": command, "env": env}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def memory_kb(pid: int) -> tuple[int, Optional[int]]:
    """(current RSS, peak RSS) in kB. Peak is None where /proc is unavailable."""
    status = Path(f"/proc/{pid}/status")
    if status.exists():
        fields = dict(line.split(":", 1) for line in status.read_text().splitlines() if ":" in line)
        return int(fields["VmRSS"].split()[0]), int(fields["VmHWM"].split()[0])
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=True)
    return int(out.stdout.strip()), None


def request(base: str, method: str, path: str, body: Optional[dict] = None, key: Optional[str] = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("X-API-Key", key)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main() -> int:
    limit_mb = float(os.environ.get("MEMORY_LIMIT_MB") or DEFAULT_LIMIT_MB)
    service = render_service()
    port = free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("SENTRY_DSN",)}
    for name, value in service["env"].items():
        if value is None and name not in DUMMY:
            env.pop(name, None)  # an optional secret: unset unless set in Render's dashboard
        else:
            env[name] = value if value is not None else DUMMY[name]
    env.pop("PYTHON_VERSION", None)  # tells Render which Python to install; not read by the app
    env["PORT"] = str(port)
    argv = [re.sub(r"\$\{?([A-Z_]+)\}?", lambda m: env.get(m.group(1), ""), part) for part in shlex.split(service["command"])]
    cwd = BACKEND.parent / service["root"] if service["root"] else BACKEND.parent
    base = f"http://127.0.0.1:{port}"
    key = env["API_KEYS"].split(",")[0]

    print(f"render.yaml start command: {service['command']}")
    print(f"Running: {' '.join(argv)} (in {cwd.relative_to(BACKEND.parent)}/), limit {limit_mb:g} MB")
    print("Environment from render.yaml: " + ", ".join(
        f"{k}={'<dummy>' if k in DUMMY else ('<unset>' if service['env'][k] is None else service['env'][k])}"
        for k in service["env"] if k != "PYTHON_VERSION"
    ))
    # The server's own log goes to a file, never an unread pipe (a full pipe would block it).
    server_log = tempfile.TemporaryFile(mode="w+", encoding="utf-8")
    server = subprocess.Popen(argv, cwd=cwd, env=env, stdout=server_log, stderr=subprocess.STDOUT, text=True)

    def server_lines() -> list[str]:
        server_log.flush()
        server_log.seek(0)
        return server_log.read().splitlines()
    peak_seen_kb = 0
    failures: list[str] = []

    def report(step: str) -> None:
        nonlocal peak_seen_kb
        rss, hwm = memory_kb(server.pid)
        peak_seen_kb = max(peak_seen_kb, hwm if hwm is not None else rss)
        peak = f"{hwm / 1024:.1f} MB" if hwm is not None else "n/a (no /proc)"
        print(f"{step:<34} RSS {rss / 1024:7.1f} MB   peak {peak}")

    try:
        started = time.monotonic()
        while True:
            if server.poll() is not None:
                print("\n".join(server_lines()[-40:]))
                raise SystemExit(f"The server exited during startup with status {server.returncode}.")
            try:
                if request(base, "GET", "/health")[0] == 200:
                    break
            except (urllib.error.URLError, ConnectionError, OSError):
                pass
            if time.monotonic() - started > STARTUP_TIMEOUT_S:
                raise SystemExit(f"The server did not answer /health within {STARTUP_TIMEOUT_S} s.")
            time.sleep(0.5)
        print(f"Started in {time.monotonic() - started:.1f} s.")
        report("after startup")

        status, body = request(base, "GET", "/transactions?limit=100")
        transactions = json.loads(body) if status == 200 else []
        txn = transactions[0] if transactions else None
        user_id = txn["user_id"] if txn else "user_001"
        steps = [
            ("HEAD /", "HEAD", "/", None, None, {200, 405}),
            ("GET /health", "GET", "/health", None, None, {200}),
            ("GET /transactions?limit=100", None, None, None, (status, body), {200}),
            ("GET /transactions/{id}", "GET", f"/transactions/{txn['transaction_id']}?explanation=false" if txn else "/transactions/none", None, None, {200}),
            ("POST /analyze", "POST", "/analyze?explanation=false", {
                "user_id": user_id, "amount": 1000.0, "merchant": "GiftCardMall", "category": "gift_cards",
                "timestamp": "2026-01-01T03:00:00", "city": "Miami", "state": "FL", "latitude": 25.7617, "longitude": -80.1918,
            }, key, {200}),
            ("POST /analyze-message", "POST", "/analyze-message?explanation=false", {
                "text": "Your account is suspended. Verify your identity at https://secure-login.example.com within 24 hours.",
            }, key, {200}),
            ("GET /cases", "GET", "/cases", None, None, {200}),
        ]
        # The statuses each step accepts. HEAD / is answered 405: the API's routes are GET
        # only. Memory is still measured; the note says so in the log.
        for name, method, path, payload, extra, accepted in steps:
            if name.startswith("GET /transactions?"):
                code = extra[0]
            else:
                code, _ = request(base, method, path, payload, extra)
            if code not in accepted:
                failures.append(f"{name} answered {code}")
            elif code == 405:
                print(f"  note: {name} is not supported by the API (405); an uptime monitor should use GET /health")
            report(f"{name} -> {code}")
    finally:
        if server.poll() is None:
            final_rss, final_hwm = memory_kb(server.pid)
            if final_hwm is not None:
                peak_seen_kb = max(peak_seen_kb, final_hwm)
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()

    # The server's SQLite version line, and with MEM_DEBUG=1 its per-step memory lines.
    wanted = [line for line in server_lines() if "SQLite " in line or "mem_debug" in line]
    if wanted:
        print("\nFrom the server's log:")
        for line in wanted:
            try:
                print("  " + json.loads(line)["message"])
            except (ValueError, KeyError, TypeError):
                print("  " + line)
    server_log.close()

    peak_mb = peak_seen_kb / 1024
    verdict = "within" if peak_mb <= limit_mb else "OVER"
    print(f"\nPeak resident memory: {peak_mb:.1f} MB, {verdict} the {limit_mb:g} MB limit.")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### Production memory\n\nPeak resident memory {peak_mb:.1f} MB against a limit of {limit_mb:g} MB "
                     f"({verdict}).\n")
    for f in failures:
        print(f"::error::Smoke step failed: {f}")
    if peak_mb > limit_mb:
        print(f"::error::Peak resident memory {peak_mb:.1f} MB exceeds MEMORY_LIMIT_MB={limit_mb:g}.")
    return 1 if failures or peak_mb > limit_mb else 0


if __name__ == "__main__":
    sys.exit(main())
