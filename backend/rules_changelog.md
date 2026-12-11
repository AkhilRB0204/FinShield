# Rule registry changelog

Every version of the transaction rule registry that has made decisions. Each
assessment's audit record carries the version id it was scored with, and this
file turns that id into a label, a date, and an account of what changed and why.

The id is a hash of everything in the registry that can change a decision: rule
weights, rule params (thresholds, curves, lists), which rules corroborate, the
review threshold, the score caps, the compound bonus and the risk-level cut-offs.
It is computed by `backend/app/registry_version.py`.

## Adding a version

1. Change the registry in `backend/app/rules.py`.
2. Run `python -m app.registry_version` from `backend/`. It prints the new id and
   a ready-to-fill entry.
3. Add the entry at the end of this file: label, date, the id, what changed and why.
   Never edit or remove an earlier entry: past decisions refer to it.
4. If the change moves the evaluation numbers, record those deliberately too:
   `python -m app.evaluate --update-baseline`.

CI runs `python -m app.registry_version --check`, which fails while the current
id is missing from this file.

Each entry has a `## vX.Y (YYYY-MM-DD)` heading and exactly one `Version id:` line.

## v1.0 (2026-12-11)

Version id: `870fcf3900be3342`

What changed: First recorded version. Nine transaction rules with these weights:
Amount anomaly 50, Micro amount 22, Velocity 25, Unusual hour 18, Category
mismatch 20, Geographic anomaly 35, Round amount 10, Daily spend spike 25, New
category burst 30. Review threshold 30; scores capped at 100, and at 45 when only
Amount anomaly, Category mismatch or Round amount fire; compound bonus of 0.08
per flag from the third, up to 1.30; levels medium from 25, high from 50,
critical from 75.

Why: Rule versioning and the audit trail start here, so decisions from this point
on can be explained and replayed. Changes before this version are in the git
history and were not versioned.
