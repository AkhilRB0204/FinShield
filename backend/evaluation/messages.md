# Message detector: labelled evaluation

FinShield's message detector scored against a labelled set of synthetic messages, before and after adding shape-based scam patterns. Produced by `python -m app.message_eval --report`.

## The message set

- 63 scam messages across 9 types and 63 legitimate messages across 9 types, in `evaluation/messages/`. Every message was written for this evaluation: phone numbers are fictional (555-01xx), links are on example.com, and none is a real message.
- Each type is split in half. The patterns were designed against the **design** half only. The **held-out** half was scored once, after the design was final.
- The design was frozen as message registry `f7050b078d2eabc7` (before the change: `3a115a72abda89a1`). Unlike the PaySim split, this freeze is a matter of process, not enforced by code. After the first held-out run, one setting was added to record the look-alike link change as data (`read_hyphenated_subdomains`), so the before registry reproduces the old detector exactly; every after score is unchanged by it, which a check confirmed message by message.
- **One author wrote every message and every rule.** The held-out half shares that author's style, so even held-out numbers are optimistic about wording from real scammers. With 3 or 4 messages per type in each half, a single message moves a type's rate by 25 to 33 points.

## Results at the review threshold of 30

| Set | Scams caught (recall) | Precision | Legitimate flagged (false-positive rate) |
|---|---:|---:|---:|
| Design, before | 3 of 32 (9.4%) | 100.0% | 0 of 32 (0.0%) |
| Design, after | 32 of 32 (100.0%) | 100.0% | 0 of 32 (0.0%) |
| Held-out, before | 5 of 31 (16.1%) | 100.0% | 0 of 31 (0.0%) |
| Held-out, after | 29 of 31 (93.5%) | 100.0% | 0 of 31 (0.0%) |

Precision is shown as 0.0% when nothing was flagged.

## Held-out compared with design

Held-out recall (93.5%) is lower than design recall (100.0%), by less than 15 points. False positives: 0 on held-out, 0 on design.

## Scam types

### Held-out half

| Type | Messages | Caught before | Caught after |
|---|---:|---:|---:|
| Impostor family or new number | 3 | 0 | 3 |
| Bank, government or company impersonation | 4 | 2 | 2 |
| Safe-account transfer | 3 | 1 | 3 |
| Refund or overpayment | 4 | 0 | 4 |
| Job or task requiring a deposit | 3 | 0 | 3 |
| Romance or emergency money request | 4 | 1 | 4 |
| Tech-support callback | 3 | 0 | 3 |
| Threat of arrest, closure or exposure | 4 | 1 | 4 |
| Gift card, wire, crypto or payment app to a stranger | 3 | 0 | 3 |

### Design half

| Type | Messages | Caught before | Caught after |
|---|---:|---:|---:|
| Impostor family or new number | 4 | 0 | 4 |
| Bank, government or company impersonation | 3 | 0 | 3 |
| Safe-account transfer | 4 | 0 | 4 |
| Refund or overpayment | 3 | 0 | 3 |
| Job or task requiring a deposit | 4 | 1 | 4 |
| Romance or emergency money request | 3 | 0 | 3 |
| Tech-support callback | 4 | 0 | 4 |
| Threat of arrest, closure or exposure | 3 | 2 | 3 |
| Gift card, wire, crypto or payment app to a stranger | 4 | 0 | 4 |

## Legitimate types

### Held-out half

| Type | Messages | Flagged before | Flagged after |
|---|---:|---:|---:|
| Verification code | 3 | 0 | 0 |
| Bank purchase or security alert | 4 | 0 | 0 |
| Delivery confirmation | 3 | 0 | 0 |
| Appointment reminder | 4 | 0 | 0 |
| Payroll or deposit notice | 3 | 0 | 0 |
| Friend asking to be paid back | 4 | 0 | 0 |
| Urgent work message | 3 | 0 | 0 |
| Family member on a new number, no request for money | 4 | 0 | 0 |
| Official notice with no request | 3 | 0 | 0 |

### Design half

| Type | Messages | Flagged before | Flagged after |
|---|---:|---:|---:|
| Verification code | 4 | 0 | 0 |
| Bank purchase or security alert | 3 | 0 | 0 |
| Delivery confirmation | 4 | 0 | 0 |
| Appointment reminder | 3 | 0 | 0 |
| Payroll or deposit notice | 4 | 0 | 0 |
| Friend asking to be paid back | 3 | 0 | 0 |
| Urgent work message | 4 | 0 | 0 |
| Family member on a new number, no request for money | 3 | 0 | 0 |
| Official notice with no request | 4 | 0 | 0 |

Legitimate messages that scored 25 or more (medium risk, though below the review threshold): "Hey, the gift card I got Mom for her birthday was $50, want to split it? Send $25 whenever" (25, Sensitive request).

## Held-out scams still missed

These were left as they are: changing the patterns after seeing the held-out half would make it a second design half. Both claim a bank's fraud team; the patterns avoid that phrase because flag details quote the message, and FinShield never shows a verdict word.

| Type | Score | Message |
|---|---:|---|
| Bank, government or company impersonation | 0 | Chase Fraud Department: We stopped a $1,940.00 payment from your account. If you did not make this payment, reply NO and a fraud specialist will call you to secure your funds. |
| Bank, government or company impersonation | 7.5 | Bank of America alert: a new payee was added to your account. If this wasn't you, call our fraud team immediately at (800) 555-0129 and do not log in. |

## Found after the freeze

A test written after the held-out run found a false positive outside the labelled set: "Your Microsoft 365 renewal is on Jan 3. Questions? Call us at 202-555-0101." scores 35 and would be flagged. The callback pattern counts "renewal" and "subscription" as alarming, and an ordinary renewal notice with a support number has both. It is kept as an expected-failure test and left unfixed here, so the held-out numbers above still measure the frozen design. A fix belongs in a separate change, checked against newly written messages.

## Red team (offline mutations, seed 42)

`python -m app.redteam --target messages --offline --seed 42`. Before is the detector as it stood before this change (after the respelling fix). The two runs did not try exactly the same variants: the red team's urgency-removal mutation strips whatever the detector counts as urgent language, so once threats and "today" were added, it stripped those too and produced different variants. Rates are comparable; counts are not identical.

| | Before | After |
|---|---:|---:|
| All variants evading | 64 of 197 (32.5%) | 53 of 199 (26.6%) |
| Urgency removed | 28 of 55 (50.9%) | 26 of 60 (43.3%) |
| Polite rewrite | 23 of 45 (51.1%) | 19 of 45 (42.2%) |
| Synonym rewording | 51 of 74 (68.9%) | 46 of 75 (61.3%) |
| Obfuscated links | 15 of 35 (42.9%) | 15 of 35 (42.9%) |
| Split or misspelled keywords | 20 of 56 (35.7%) | 19 of 56 (33.9%) |
| Look-alike letters | 11 of 38 (28.9%) | 10 of 38 (26.3%) |
| Zero-width characters | 5 of 33 (15.2%) | 4 of 33 (12.1%) |

## What changed

- **Shape-based patterns** in the Known scam pattern rule: each needs who the sender claims to be (a relative on a new number, a tax office, a romantic partner, a prize, a job) **and** what they ask for (money by a payment app or wire, a callback to a number the message supplies, gift-card codes, a deposit). Neither part alone matches.
- **Threats count as urgent language:** arrest, warrant, legal action, disconnection, closure, and "today".
- **Payment apps and wire services** (Zelle, Venmo, Cash App, Western Union, MoneyGram) count a little on their own (15 points), so "Venmo me for dinner" stays low.
- **Look-alike links** now read brand names in hyphenated subdomains (`usps-redelivery.example.net`).
- Transaction rules and the review threshold are unchanged.
