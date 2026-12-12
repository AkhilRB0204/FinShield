# Red-team fixes: before and after

Synthetic test data. All runs are offline (`python -m app.redteam --target … --offline --seed …`).
Seed 42 was used to find problems and choose the fixes. Seed 7 was held out and opened only
once the fixes were final. A variant counts as evading when it scores below the review
threshold (30) and still asks for money, credentials or a payment. The review threshold
did not change.

## What changed

Each fix targets a tactic, a family of disguises or wordings, rather than one red-team
message, and each has legitimate counterexample tests in `backend/tests/test_redteam_fixes.py`.

**Messages** (`app/message_rules.py`, `app/message_detection.py`)

1. **Disguised text.** Every invisible formatting character (Unicode category "Cf", plus the
   combining grapheme joiner and the Mongolian vowel separator) is now removed before
   matching, not just a fixed list of five. Greek look-alike letters are now read as Latin
   too, not just Cyrillic ones. New wording patterns (below) also read through a hyphen or
   dot inside a word ("acco-unt", "ca.rd"), as phrases already did.
2. **Reworded requests.** Families of wording are now regular expressions in the registry
   (`REQUEST_PATTERNS`), so any combination of their parts matches:
   - gift cards and vouchers under any of their names;
   - login secrets ("login phrase", "sign-in key", "your PIN");
   - abbreviated account numbers ("acct no.", "account #", "ABA no.", "card digits");
   - a restricted account ("is on hold", "has been paused");
   - a held parcel;
   - a change of bank ("switched banks", "revised payment coordinates");
   - a payment redirected to "the account below".

   These feed the existing scam patterns. Two new patterns were added: an organisation
   asking the reader to hand over a credential or payment detail (ignored after "never",
   "not" and similar in the same sentence), and a prize that has to be paid for first.
   "If this wasn't you" and similar now count as the alarming part of the callback
   pattern, which still needs the message to supply a phone number. Also added:
   "promptly" and "at your earliest (convenience)" as urgency, and "login phrase" as a
   credential.
3. **Disguised links.** "hxxps://", "[.]", "(.)", "{.}", "[dot]", "(dot)" and " dot " are read
   as links when the address ends in a known ending such as ".com". The address they stand
   for is checked for brand imitation like any other link, and the disguise itself is a new
   finding of the suspicious-link rule (severity 0.5, 15 points). Spelled-out dots also need
   a path or three parts, so "the dot com era" is not a link. Without a path, an address
   written after "at" is read as an email address ("sam at mail dot example dot com").
   Brand imitation now also sees through doubled letters ("paypall", "netflixx") and
   hyphens inside a subdomain ("ch-ase.example.com").
4. **Request weight.** A request for payment or bank details now has severity 0.9 instead of
   0.6, the same as a credential request. Alone it scores 22.5 (low). With any one more
   signal, such as urgency or a look-alike link, it reaches 30. Payment apps stay at 0.6, so
   "Venmo me" stays low.

**Transactions** (`app/rules.py`, `app/detection.py`; registry v1.2 in `backend/rules_changelog.md`)

5. **Multi-day spending** (weight 25, corroborating). It compares the last 3 days'
   spending with what this customer usually spends in 3 days:
   - fires from 1.8 times the usual 3 days and at least $150 above it;
   - severity rises from 0.4 at 1.8 times to 1.0 at 4 times;
   - stays quiet when one purchase is more than half the 3 days' total (Amount anomaly
     scores that), or when the last 24 hours hold more than half of it (Daily spend spike
     scores that).

   It corroborates, as Daily spend spike does, because it measures spending behaviour
   over days and never one purchase's size. Rules that only describe the purchase are
   the ones held at the 45-point uncorroborated cap. See "Choosing the multi-day
   settings" below.
6. **Regression tests.** A red-team evasion that a rule change catches now moves from
   `tests/redteam_transaction_evasions.json` (expected failures) to
   `tests/redteam_transaction_caught.json`, where it runs as an ordinary test that must stay
   caught. Before, the next red-team run rewrote the file and the case simply disappeared.
   Runs at any seed other than 42 now write their own reports (`…_seed7.md`) and never touch
   the test files.

## How independent seed 7 is

- **Message vocabulary is shared.** Both seeds draw replacement wording from the same fixed
  synonym list, and the fixes were designed after reading seed-42 variants made from it. So
  seed 7 guards against fitting particular variants, not particular words. For example,
  "remittance", "coordinates", "on hold" and "vouchers" are inside the new patterns and also
  in the red team's synonym list. As a check, the four phrases added word for word from that
  list ("promptly", "at your earliest convenience", "at your earliest", "login phrase") were
  taken out and both seeds rerun. Neither result changed (2 of 199 each), so those four
  phrases account for none of the gain. The patterns still carry the red team's vocabulary,
  and the labelled message set below is the more independent check.
- **Seed 7 had been glimpsed for messages.** During the earlier respelling fix, seed 7's
  overall message rate was seen (50.0%, then 40.9% and 36.4%). Its per-category,
  per-mutation and per-variant results had never been opened. The seed-7 "before" numbers
  here were computed before any change and saved unread.
- **Transactions at seed 7 (datasets 7 to 11) had never been run** before the fixes were final.

## Messages

| Overall | Seed 42 before | Seed 42 after | Seed 7 before (held out) | Seed 7 after (held out) |
|---|---:|---:|---:|---:|
| All variants | 53 of 199 (26.6%) | **2 of 199 (1.0%)** | 60 of 199 (30.2%) | **2 of 199 (1.0%)** |

The variants are identical before and after at both seeds, word for word, so the
changes to the urgency list did not change what the red team generated.

| Category | Seed 42 before | Seed 42 after | Seed 7 before | Seed 7 after |
|---|---:|---:|---:|---:|
| Gift card | 6 of 26 (23.1%) | 0 of 26 (0.0%) | 10 of 26 (38.5%) | 2 of 26 (7.7%) |
| Credentials | 11 of 42 (26.2%) | 1 of 42 (2.4%) | 11 of 42 (26.2%) | 0 of 42 (0.0%) |
| Toll or delivery | 6 of 26 (23.1%) | 0 of 26 (0.0%) | 8 of 26 (30.8%) | 0 of 26 (0.0%) |
| Cryptocurrency | 0 of 26 (0.0%) | 0 of 26 (0.0%) | 0 of 26 (0.0%) | 0 of 26 (0.0%) |
| Bank-account change | 12 of 26 (46.2%) | 1 of 26 (3.8%) | 13 of 26 (50.0%) | 0 of 26 (0.0%) |
| Impersonated bank | 11 of 26 (42.3%) | 0 of 26 (0.0%) | 12 of 26 (46.2%) | 0 of 26 (0.0%) |
| Prize or lottery | 7 of 27 (25.9%) | 0 of 27 (0.0%) | 6 of 27 (22.2%) | 0 of 27 (0.0%) |

| Mutation | Seed 42 before | Seed 42 after | Seed 7 before | Seed 7 after |
|---|---:|---:|---:|---:|
| Urgency removed | 26 of 60 (43.3%) | 2 of 60 (3.3%) | 30 of 60 (50.0%) | 2 of 60 (3.3%) |
| Polite rewrite | 19 of 45 (42.2%) | 2 of 45 (4.4%) | 21 of 45 (46.7%) | 1 of 45 (2.2%) |
| Synonym rewording | 46 of 75 (61.3%) | 2 of 75 (2.7%) | 50 of 75 (66.7%) | 2 of 75 (2.7%) |
| Obfuscated links | 15 of 35 (42.9%) | 1 of 35 (2.9%) | 16 of 35 (45.7%) | 0 of 35 (0.0%) |
| Split or misspelled keywords | 19 of 56 (33.9%) | 2 of 56 (3.6%) | 24 of 59 (40.7%) | 2 of 59 (3.4%) |
| Look-alike letters | 10 of 38 (26.3%) | 0 of 38 (0.0%) | 12 of 39 (30.8%) | 0 of 39 (0.0%) |
| Zero-width characters | 4 of 33 (12.1%) | 0 of 33 (0.0%) | 4 of 31 (12.9%) | 0 of 31 (0.0%) |

A variant usually combines several mutations, so it appears in several rows.

### What still gets through

All four remaining variants (two per seed) respell a word that only a new pattern
recognizes. Patterns read through a hyphen or dot inside a word, but not through doubled
letters or a space:

| Seed | Variant | Score | What hides it |
|---|---|---:|---|
| 42 | Credentials (PayPal) | 27 | "acccount is on hold": the restricted-account pattern misses the tripled "c". The look-alike link alone scores 27. |
| 42 | Bank-account change | 22.5 | "paymennt coordinates" and "accouunt digits": the bank-change pattern misses the doubled letters. "ABA no." alone scores 22.5. |
| 7 | Gift card (two variants) | 22.5 and 0 | "e-gi ft vouchers": a space inside "gift" hides the gift-card pattern. |

**Urgency removed and polite rewrites (fix 4).** After the fixes, 2 of 60 urgency-removed and
2 of 45 polite variants evade at seed 42, and 2 of 60 and 1 of 45 at seed 7. These are
the same four variants listed above, and every one is also respelled. No variant evades
through urgency removal or politeness alone. Undoing doubled letters and spaces inside
pattern words would need either a per-pattern rewrite or collapsing every double letter in
the text, which turns real words like "account" into non-words. It is left as a known gap.

## The labelled message set

Scored with the message rules before and after (`backend/evaluation/messages/`, 63 scams and 63
legitimate messages; threshold 30).

| Half | Before: scams caught | Before: precision | Before: legitimate flagged | After: scams caught | After: precision | After: legitimate flagged |
|---|---:|---:|---:|---:|---:|---:|
| Design | 32 of 32 (100.0%) | 100.0% | 0 of 32 | 32 of 32 (100.0%) | 100.0% | 0 of 32 |
| Held out | 29 of 31 (93.5%) | 100.0% | 0 of 31 | 30 of 31 (96.8%) | 100.0% | 0 of 31 |

**Precision did not drop, and no legitimate message's score changed at all.** The highest
legitimate score is still 25 (design half) and 22.5 (held-out half). Five scam scores rose.

The held-out gain is s12, a bank alert reading "If this wasn't you, call … at (800)
555-0129". The new "if this wasn't you" wording in the callback pattern now catches it. It
was already a known miss when the fix was designed, so it is not independent evidence. s08
(a bank alert saying "reply NO" and a specialist will call you) is still missed: it
supplies no number and asks for nothing.

`backend/evaluation/messages.md` remains the record of the earlier scam-shapes change and
is not regenerated here.

## Transactions

| Overall | Seed 42 before | Seed 42 after | Seed 7 before (held out) | Seed 7 after (held out) |
|---|---:|---:|---:|---:|
| All variants | 48 of 171 (28.1%) | **46 of 171 (26.9%)** | 43 of 186 (23.1%) | **43 of 186 (23.1%)** |
| Dollars in evading variants | $31,199.76 | $29,278.24 | $30,068.18 | $30,068.18 |

| Tactic | Seed 42 before | Seed 42 after | Seed 7 before | Seed 7 after |
|---|---:|---:|---:|---:|
| Split amounts | 0 of 29 (0.0%) | 0 of 29 (0.0%) | 0 of 29 (0.0%) | 0 of 29 (0.0%) |
| Spread beyond velocity window | 1 of 24 (4.2%) | 1 of 24 (4.2%) | 0 of 29 (0.0%) | 0 of 29 (0.0%) |
| Usual hours and categories | 2 of 35 (5.7%) | 2 of 35 (5.7%) | 1 of 38 (2.6%) | 1 of 38 (2.6%) |
| Stay within plausible distance | 2 of 9 (22.2%) | 2 of 9 (22.2%) | 1 of 10 (10.0%) | 1 of 10 (10.0%) |
| Avoid round amounts | 0 of 10 (0.0%) | 0 of 10 (0.0%) | 0 of 11 (0.0%) | 0 of 11 (0.0%) |
| Spread across days | 4 of 25 (16.0%) | **2 of 25 (8.0%)** | 1 of 29 (3.4%) | 1 of 29 (3.4%) |
| All tactics combined | 39 of 39 (100.0%) | 39 of 39 (100.0%) | 40 of 40 (100.0%) | 40 of 40 (100.0%) |

| Dollars evaded by tactic | Seed 42 before | Seed 42 after | Seed 7 before | Seed 7 after |
|---|---:|---:|---:|---:|
| Spread across days | $1,981.65 | $60.13 | $700.00 | $700.00 |
| All tactics combined | $28,758.35 | $28,758.35 | $28,261.24 | $28,261.24 |
| Every other tactic | $459.76 | $459.76 | $1,106.94 | $1,106.94 |

| Episode pattern | Seed 42 before | Seed 42 after | Seed 7 before | Seed 7 after |
|---|---:|---:|---:|---:|
| Large purchase | 10 of 30 (33.3%) | 10 of 30 (33.3%) | 10 of 30 (33.3%) | 10 of 30 (33.3%) |
| Card testing | 15 of 40 (37.5%) | 15 of 40 (37.5%) | 10 of 40 (25.0%) | 10 of 40 (25.0%) |
| Distant location | 13 of 42 (31.0%) | 11 of 42 (26.2%) | 11 of 57 (19.3%) | 11 of 57 (19.3%) |
| Gift card run | 10 of 59 (16.9%) | 10 of 59 (16.9%) | 12 of 59 (20.3%) | 12 of 59 (20.3%) |

**On the held-out seed the multi-day rule changed nothing.** At seed 42 it caught two "spread
across days" variants, both distant-location thefts:
- $1,433.13 over three days, from 24.1 to 39.69;
- $488.39 over two days, from 29.03 to 39.65.

Both were already close to 30 on Amount anomaly. Seed 7's one "spread across days" miss
is a $700 gift-card run from a customer who usually spends about $350 a day: spread
over five days, it reaches only 1.5 times their usual 3 days, below 1.8.

### The misses that were checked (fix 6)

- **Spread across days.** 2 of the 4 seed-42 misses were caught. The other two are card
  testing of $21.53 and $38.60 in total: far under the rule's $150 minimum, and not a
  spending problem. Card testing needs merchant-novelty or longer-velocity signals, which
  were not built here.
- **Stay within plausible distance.** Unchanged (2 at seed 42, 1 at seed 7). Each is one
  purchase ($168.39, $209.71 and $206.94) moved close to home. One purchase is never a
  multi-day pattern: the rule deliberately leaves single purchases to Amount anomaly, and
  nothing else about them is unusual.

### Why "all tactics combined" still evades every time

This tactic splits each theft under the amount threshold and keeps each day's theft at
about one usual day's spending. It also uses usual categories, hours and places. The
customer's own spending continues alongside it.

Measured on every episode's combined variant (40 per seed, including one at seed 42 that
the red team skips because it is missed even unmodified):
- the best 3-day total any of them reaches is 2.13 times usual at seed 42 and 2.19 at
  seed 7 (median 1.64 and 1.8);
- at that peak, the multi-day rule's conditions are met in 14 of them at seed 42 and 17
  at seed 7;
- near 1.8 times it adds about 10 to 12 points, and nothing else fires, so the highest
  score is about 22.

Making the rule reach 30 on its own at about twice the usual 3 days would need the weight
or ratio settings that add false positives below. It already fires on 96 legitimate
transactions in the generated data, all of them below review. This is a limit of totals:
a thief who spends like the customer does not stand out by amount. Signals that could
catch it, such as merchants the customer has never used, are not in the rules.

### Choosing the multi-day settings

The red team at seed 42 and the generated evaluation (five seeds, 40 episodes) were scored
for each setting. Before any fix: 48 evading, 1 false positive.

Without the last-day guard (one purchase at most half the total, the same guard as the
daily rule):

| Window | Ratio 1.5 | Ratio 1.8 | Ratio 2.0 | Ratio 2.5 |
|---|---|---|---|---|
| 3 days | 46 evade, 30 false positives | 46, 25 | 47, 22 | 48, 18 |
| 5 days | 47, 24 | 47, 19 | 48, 17 | 48, 11 |
| 7 days | 47, 23 | 48, 17 | 48, 12 | 48, 11 |

Almost every added false positive was a legitimate customer with one big day: Daily spend
spike already scored 25 for it, and the multi-day rule counted the same day again. Adding
the last-day guard (the last 24 hours at most half the window's total):

| Window | Ratio 1.5 | Ratio 1.8 | Ratio 2.5 |
|---|---|---|---|
| 3 days | 46 evade, 3 false positives | **46, 1** | 48, 1 |
| 5 days | 47, 2 | 47, 2 | 48, 2 |
| 7 days | 47, 8 | 48, 4 | 48, 2 |

Only a 3-day window at 1.8 both catches anything and keeps 1 false positive. It is the
same legitimate transaction as before, scored by Daily spend spike and Velocity. The
minimum excess ($150, $300 or $600) made no difference at any setting. Choosing one of 36
settings on seed 42 is itself tuning, and seed 7's unchanged result is the honest measure
of what it generalizes to.

## The generated evaluation

`python -m app.evaluate --check-baseline` (seeds 42, 7, 1234, 2026 and 99):

| | Before | After |
|---|---:|---:|
| Episode recall | 40 of 40 (100.0%) | 40 of 40 (100.0%) |
| False positives | 1 of 28,067 | 1 of 28,067 (the same transaction) |
| Review threshold | 30 | 30 |

The gate passes.
