"""Test-session setup.

``FINSHIELD_TEST_WEIGHTS``, when set, is a JSON object of transaction rule
weights ({"velocity": 30.0, ...}) applied to the in-memory registry of this test
process only. The tuning agent sets it to check that a proposal keeps every test
passing. Nothing is written: ``rules.py`` is never touched, and the change ends
with the process.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace

from tests.keys import TEST_API_KEY, TEST_DEMO_KEY

# Test keys, whatever backend/.env says: protected endpoints refuse requests
# when no keys are configured, and tests send ``tests.keys.AUTH_HEADERS``.
os.environ["API_KEYS"] = TEST_API_KEY
os.environ["DEMO_API_KEYS"] = TEST_DEMO_KEY
# Tests never reach a real model. ``app.main`` loads ``backend/.env`` on import, and
# ``load_dotenv`` never overrides a variable that is already set, even to "", so a
# developer's real key stays out of every test. Tests that need a key set a fake one.
os.environ["GEMINI_API_KEY"] = ""
os.environ.pop("LLM_MODEL", None)

_weights = os.environ.get("FINSHIELD_TEST_WEIGHTS")
if _weights:
    from app.rules import RULES

    for _name, _weight in json.loads(_weights).items():
        RULES[_name] = replace(RULES[_name], weight=float(_weight))
