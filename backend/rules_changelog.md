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

## v1.1 (2026-12-11)

Version id: `a4d318e74a7a8a38`

What changed: Adds a tenth rule, Account drain (weight 40, corroborating). It
judges transfers and cash-outs only, against the customer's own history: it needs
at least 5 earlier transactions and 7 days of history, then compares the money
moved out within 6 hours with the customer's usual monthly spending over the
previous 30 days. It fires from half a month's spending, and only alongside a
behavioural signal: a transfer to someone this customer has never paid, or a
cash-out soon after a transfer. Severity rises from 0.4 at half a month to 0.8 at
two months, plus 0.1 for a new payee and up to 0.2 for speed, capped at 1. All
other rules, the threshold, caps, compound bonus and levels are unchanged.

Why: Moving most of what a customer usually spends to a new payee, or straight to
cash, is a common pattern in account takeover. The rule corroborates because it
never fires on size alone. On the generated data it changes nothing (40 of 40
episodes, 1 false positive, the same as v1.0), because that data has no transfers.
On the PaySim tuning set (steps 1 to 400) it never fired, because almost every
transfer there comes from an account with no earlier history; see
`backend/evaluation/paysim.md`.

## v1.2 (2026-12-11)

Version id: `3ac516cf0952fe35`

What changed: Adds an eleventh rule, Multi-day spending (weight 25, corroborating).
It compares the last 3 days' spending, including this transaction, with what the
customer usually spends in 3 days (their daily average over the previous 30 days,
with at least 14 days of history). It fires from 1.8 times the usual amount and at
least $150 above it. It stays quiet when one purchase is more than half the 3 days'
total, which Amount anomaly scores, or when the last 24 hours hold more than half
of it, which Daily spend spike scores. Severity rises from 0.4 at 1.8 times to 1.0
at 4 times. All other rules, the threshold, caps, compound bonus and levels are
unchanged.

Why: The red team spread thefts across several days so that no single day spiked
(the "Spread across days" tactic). The rule corroborates for the same reason Daily
spend spike does: it measures spending behaviour over days, never one purchase's
size. The window and guards were chosen on the seed-42 red team and the generated
data. Windows of 5 and 7 days, and versions without the last-day guard, added up
to 30 false positives on legitimate customers whose one big day already fired
Daily spend spike. On the generated data it changes nothing (40 of 40 episodes, 1
false positive, the same transaction as in v1.1). The red-team results before and
after are in `backend/evaluation/redteam_before_after.md`.
