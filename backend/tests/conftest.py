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

_weights = os.environ.get("FINSHIELD_TEST_WEIGHTS")
if _weights:
    from app.rules import RULES

    for _name, _weight in json.loads(_weights).items():
        RULES[_name] = replace(RULES[_name], weight=float(_weight))
