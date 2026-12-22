# Message detector: labelled evaluation

FinShield's message detector scored against a labelled set of synthetic messages, before and after adding shape-based scam patterns. Produced by `python -m app.message_eval --report`.

## The message set

- 63 scam messages across 9 types and 63 legitimate messages across 9 types, in `evaluation/messages/`. Every message was written for this evaluation: phone numbers are fictional (555-01xx), links are on example.com, and none is a real message.
- Each type is split in half. The patterns were designed against the **design** half only. The **held-out** half was scored once, after the design was final.
- The design was frozen as message registry `5eaafe16c4ce5087` (before the change: `3a115a72abda89a1`). Unlike the PaySim split, this freeze is a matter of process, not enforced by code. After the first held-out run, one setting was added to record the look-alike link change as data (`read_hyphenated_subdomains`), so the before registry reproduces the old detector exactly; every after score is unchanged by it, which a check confirmed message by message.
- **One author wrote every message and every rule.** The held-out half shares that author's style, so even held-out numbers are optimistic about wording from real scammers. With 3 or 4 messages per type in each half, a single message moves a type's rate by 25 to 33 points.

## Results at the review threshold of 30

| Set | Scams caught (recall) | Precision | Legitimate flagged (false-positive rate) |
|---|---:|---:|---:|
| Design, before | 3 of 32 (9.4%) | 100.0% | 0 of 32 (0.0%) |
| Design, after | 32 of 32 (100.0%) | 100.0% | 0 of 32 (0.0%) |
| Held-out, before | 5 of 31 (16.1%) | 100.0% | 0 of 31 (0.0%) |
| Held-out, after | 30 of 31 (96.8%) | 100.0% | 0 of 31 (0.0%) |

Precision is shown as 0.0% when nothing was flagged.

## Held-out compared with design

Held-out recall (96.8%) is lower than design recall (100.0%), by less than 15 points. False positives: 0 on held-out, 0 on design.

## Scam types

### Held-out half

| Type | Messages | Caught before | Caught after |
|---|---:|---:|---:|
| Impostor family or new number | 3 | 0 | 3 |
| Bank, government or company impersonation | 4 | 2 | 3 |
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

## Found after the freeze

A test written after the held-out run found a false positive outside the labelled set: "Your Microsoft 365 renewal is on Jan 3. Questions? Call us at 202-555-0101." scores 35 and would be flagged. The callback pattern counts "renewal" and "subscription" as alarming, and an ordinary renewal notice with a support number has both. It is kept as an expected-failure test and left unfixed here, so the held-out numbers above still measure the frozen design. A fix belongs in a separate change, checked against newly written messages.

## Red team (offline mutations, seed 42)

`python -m app.redteam --target messages --offline --seed 42`. Before is the detector as it stood before this change (after the respelling fix). The two runs did not try exactly the same variants: the red team's urgency-removal mutation strips whatever the detector counts as urgent language, so once threats and "today" were added, it stripped those too and produced different variants. Rates are comparable; counts are not identical.

| | Before | After |
|---|---:|---:|
| All variants evading | 64 of 197 (32.5%) | 4 of 199 (2.0%) |
| Urgency removed | 28 of 55 (50.9%) | 4 of 60 (6.7%) |
| Polite rewrite | 23 of 45 (51.1%) | 2 of 45 (4.4%) |
| Synonym rewording | 51 of 74 (68.9%) | 4 of 75 (5.3%) |
| Obfuscated links | 15 of 35 (42.9%) | 1 of 35 (2.9%) |
| Split or misspelled keywords | 20 of 56 (35.7%) | 3 of 56 (5.4%) |
| Look-alike letters | 11 of 38 (28.9%) | 0 of 38 (0.0%) |
| Zero-width characters | 5 of 33 (15.2%) | 0 of 33 (0.0%) |

## What changed

- **Shape-based patterns** in the Known scam pattern rule: each needs who the sender claims to be (a relative on a new number, a tax office, a romantic partner, a prize, a job) **and** what they ask for (money by a payment app or wire, a callback to a number the message supplies, gift-card codes, a deposit). Neither part alone matches.
- **Threats count as urgent language:** arrest, warrant, legal action, disconnection, closure, and "today".
- **Payment apps and wire services** (Zelle, Venmo, Cash App, Western Union, MoneyGram) count a little on their own (15 points), so "Venmo me for dinner" stays low.
- **Look-alike links** now read brand names in hyphenated subdomains (`usps-redelivery.example.net`).
- Transaction rules and the review threshold are unchanged.

## Generalization fix: unseen tactics (heldout_v2)

An independent tester's unseen scams were mostly missed (3 of 10 caught, 0 of 18 legitimate flagged). The fix targets the tactics behind those misses, not the tester's messages, which are not in this repository. `evaluation/messages/heldout_v2.jsonl` (41 messages: at least 3 scams and 1 legitimate counterexample per tactic) was written **before** the fix, its scores with the unchanged detector were frozen in `evaluation/messages/v2_before.json` together with the file's SHA-256, and it was scored with the fixed detector once, for this report. A test fails if the file changes after the freeze. The same author wrote heldout_v2 and the fix, so even these numbers are somewhat optimistic.

Flagged means a score of at least 30, the unchanged review threshold.

| Set | Scams caught before | Scams caught after | Legitimate flagged before | Legitimate flagged after |
|---|---:|---:|---:|---:|
| Labelled set, design half | 32/32 | 32/32 | 0/32 | 0/32 |
| Labelled set, held-out half | 30/31 | 30/31 | 0/31 | 0/31 |
| heldout_v2 | 8/27 | 24/27 | 0/13 | 0/13 |

**Clean held-out result: 23 of 27 scams caught and 0 of 13 legitimate flagged**, from the one time heldout_v2 was scored (`evaluation/messages/v2_after_once.json`). After seeing which scam it missed (`v2s04`, a fake order alert with a link to cancel), a follow-up fix added a pattern for purchase alerts with a link to cancel or dispute, designed on new examples in the tests. The "after" columns below include that follow-up, so for that tactic they are not a held-out measure.

### heldout_v2 by type

| Type | Kind | Messages | Flagged before | Flagged after the fix, scored once | Flagged after the follow-up |
|---|---|---:|---:|---:|---:|
| Link written as a bare domain | Scam | 4 | 2 | 3 | 4 |
| Account-security alarm with a link | Scam | 4 | 1 | 4 | 4 |
| Prize that requires a fee | Scam | 4 | 4 | 4 | 4 |
| Emergency money request with secrecy | Scam | 4 | 0 | 4 | 4 |
| Buyer overpayment | Scam | 4 | 1 | 4 | 4 |
| Investment pitch with promised returns | Scam | 4 | 0 | 4 | 4 |
| Opener with no request (not caught on purpose) | Scam | 3 | 0 | 0 | 0 |
| Message that mentions a website | Legitimate | 2 | 0 | 0 | 0 |
| Real security notice | Legitimate | 2 | 0 | 0 | 0 |
| Real prize or small fee | Legitimate | 2 | 0 | 0 | 0 |
| Real family emergency | Legitimate | 2 | 0 | 0 | 0 |
| Real marketplace payment or refund | Legitimate | 2 | 0 | 0 | 0 |
| Real investment message | Legitimate | 2 | 0 | 0 | 0 |
| Real introduction | Legitimate | 1 | 0 | 0 | 0 |

### heldout_v2 scams still missed

- `v2s25` (Opener with no request (not caught on purpose)), score 0.0
- `v2s26` (Opener with no request (not caught on purpose)), score 0.0
- `v2s27` (Opener with no request (not caught on purpose)), score 0.0

Openers with no request ("Hi, is this Kevin?") are left uncaught on purpose: with nothing asked for, nothing tells a scam opener from a wrong number. See the README's known limits.

### What changed in this fix

- **Bare domains are links.** `word.word.tld` with no `https://` and no path is read as a link when it ends in a listed ending (`read_bare_domains` in the Suspicious link rule). "e.g.", "Node.js", "3.5", "U.S." and email addresses are not.
- **Security alarm with a link:** a blocked login, unusual sign-in or unknown device, an instruction to secure or confirm the account, and a link that is not the brand's own site.
- **Prize with a fee:** a prize, giveaway, draw or winnings with a fee tied to claiming it (activation, release, processing, shipping, or tax before payout). It replaces the old prize shape, which counted any "fee" or "tax" next to an amount and so flagged a raffle's ticket price.
- **Emergency with secrecy:** a relative, an emergency (accident, bail, hospital, stranded), a request to keep it secret or a lawyer who will call, and money.
- **Overpayment:** a payment or check, more than the price, and the difference sent back or to a mover or shipper.
- **Purchase alert with a link (follow-up):** a purchase, order or charge, an instruction to cancel or dispute it, and a link that is not the brand's own site. Real alerts that say to call the number on the card or link to the brand's own site do not match.
- **Investment pitch:** guaranteed or per-day/per-week returns, a mentor, platform or trading group, and a small start. No longer needs cryptocurrency to be named.
- Transaction rules and the review threshold are unchanged.

## Code theft, identity numbers and advance payment (heldout_v3)

Three tactics: someone posing as a bank, carrier or app (or a stranger "who sent a code by mistake") asking the reader to read back a one-time code; a benefits program, insurer or employer asking for a Medicare number, SSN or routing and account numbers; and a deposit or fee by payment app for a pet, rental or item the reader cannot see. The fix targets the tactics, not any tester's messages, which are not in this repository. `evaluation/messages/heldout_v3.jsonl` (25 messages: at least 5 scams and 3 legitimate counterexamples per tactic) was written **before** any rule changed. Every message's score with the unchanged detector, on all four sets, was frozen in `evaluation/messages/v3_before.json` with the file's SHA-256, and heldout_v3 was scored with the fix once (`evaluation/messages/v3_after_once.json`). A test fails if the file changes after the freeze. The same author wrote heldout_v3 and the fix, so these numbers are somewhat optimistic.

Flagged means a score of at least 30, the unchanged review threshold.

| Set | Scams caught before | Scams caught after | Legitimate flagged before | Legitimate flagged after |
|---|---:|---:|---:|---:|
| Labelled set, design half | 32/32 | 32/32 | 0/32 | 0/32 |
| Labelled set, held-out half | 30/31 | 30/31 | 0/31 | 0/31 |
| heldout_v2 | 24/27 | 24/27 | 0/13 | 0/13 |
| heldout_v3 | 2/16 | 13/16 | 0/9 | 0/9 |

### heldout_v3 by type

| Type | Kind | Messages | Flagged before | Flagged after |
|---|---|---:|---:|---:|
| Request to read back a verification code | Scam | 6 | 0 | 4 |
| Request for an identity or account number | Scam | 5 | 2 | 4 |
| Advance payment for something unseen | Scam | 5 | 0 | 5 |
| Real verification-code text | Legitimate | 3 | 0 | 0 |
| Real benefits or HR reminder | Legitimate | 3 | 0 | 0 |
| Real rental application or bill split | Legitimate | 3 | 0 | 0 |

### heldout_v3 scams still missed

- `v3s05` (Request to read back a verification code), score 22.5
- `v3s06` (Request to read back a verification code), score 22.5
- `v3s09` (Request for an identity or account number), score 22.5

Left unfixed, so heldout_v3 stays a held-out measure. Why each was missed:
- `v3s05`: "If you did **not** request this, text us back the code". The negation that keeps real code texts ("do not share this code") low reads the earlier "not" in the same sentence as negating the request.
- `v3s06`: the code is promised for later ("you'll get a text with a code") rather than said to be sent, and "tell me the numbers" does not name the code.
- `v3s09`: "routing and account numbers": the identity-number pattern needs "routing" followed directly by "number".

### What changed in this fix

- **Code handed over:** a company, carrier, app, agent or a stranger "who sent it by mistake", and a request to read, reply with, share, tell or send a one-time code. Also a code the sender says they just sent with "read it back" or "send it to us". Entering a code, or "share your referral code", does not count, and "never share this code" is read as a negation, so real code texts stay low.
- **Identity number requested:** Medicare, Medicaid, the Social Security Administration, the IRS, an insurer, HR or payroll, and a request to reply with, provide, verify or send a Medicare number, member ID, SSN, date of birth, or routing or account number. "We will never ask for your Medicare number" is negated.
- **Upfront payment for something unseen:** an absent owner, keys by post, or a courier, airline or pet transport; a deposit, hold, rent or fee; and Zelle, Cash App, Venmo, "friends and family" or a wire. A second shape needs "other people are interested" in place of the absence. A payment-app request alone, such as splitting a bill, matches neither.
- All three are data in the Known scam pattern rule's registry (patterns, negated patterns, structures). No detection code, transaction rule or review threshold changed.
