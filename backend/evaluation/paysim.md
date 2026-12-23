# FinShield transaction rules on PaySim

PaySim is a public synthetic mobile-money dataset (about 6.4 million transactions, one step per hour). FinShield was not built around it, so it tests the rules on data they were not written for. This report was produced by `python -m app.external_eval --report`, and the numbers are saved in `evaluation/paysim_results.json`.

## How the data was split

- **Tuning set: steps 1 to 400** (5,787,030 rows). The Account drain rule was designed and checked on these steps only. A tuning run stops reading the file after step 400.
- **Held-out set: steps 401 onward** (575,590 rows). It was run once, on 2026-12-11, after the design was frozen as v1.1 (`a4d318e74a7a8a38`) on 2026-12-11. The code refuses to read a held-out row unless the live registry matches the freeze, and refuses a second report on the same freeze.
- **History:** when scoring the held-out set, a customer's earlier transactions (from step 1) count as history, as they would for a bank; their labels are never kept. A second held-out run ignores everything before step 401, as a lower bound.
- **Columns:** only step, type, amount, origin, destination and the label are read. The balance columns and PaySim's own flag are never read: the balances give the label away, because transactions labelled fraud were cancelled.

## Before and after Account drain, at threshold 30

Before is registry v1.0 (`870fcf3900be3342`), without Account drain; after is v1.1 (`a4d318e74a7a8a38`), with it.

| Set | Registry | Labelled fraud | Caught | Recall | Precision | Legitimate flagged | False-positive rate |
|---|---|---:|---:|---:|---:|---:|---:|
| Tuning | v1.0 | 4,477 | 0 | 0.00% | 0.00% | 0 of 4,511,186 | 0.00% |
| Tuning | v1.1 | 4,477 | 0 | 0.00% | 0.00% | 0 of 4,511,186 | 0.00% |
| Held-out | v1.0 | 3,736 | 0 | 0.00% | 0.00% | 0 of 443,937 | 0.00% |
| Held-out | v1.1 | 3,736 | 0 | 0.00% | 0.00% | 0 of 443,937 | 0.00% |
| Held-out, without earlier history | v1.1 | 3,736 | 0 | 0.00% | 0.00% | 0 of 443,937 | 0.00% |

Precision is shown as 0.00% when nothing was flagged.

## Held-out compared with tuning

Recall is 0% on both sets, so held-out has nothing to fall short of. That is not evidence that the rule works: it did not fire on fraud in either set. The false-positive rate is 0.00% on held-out and 0.00% on tuning.

## Where Account drain fired

| Set | Fired on labelled fraud | Fired on legitimate | Of those, on debits | Labelled-fraud transfers and cash-outs | Too little history to judge | No earlier transaction at all |
|---|---:|---:|---:|---:|---:|---:|
| Tuning | 0 | 0 | 0 | 4,473 | 4,473 | 4,468 |
| Held-out | 0 | 0 | 0 | 3,724 | 3,724 | 3,716 |
| Held-out, without earlier history | 0 | 0 | 0 | 3,724 | 3,724 | 3,724 |

Debits count as cash-outs (money sent out of the service). The debit column shows how often that choice mattered.

## Generated data

FinShield's own evaluation: five seeded synthetic datasets, episode recall and false positives at threshold 30.

| | Episodes caught | False positives |
|---|---:|---:|
| CI baseline | 40 of 40 | 1 of 28,067 |
| Before (v1.0) | 40 of 40 | 1 of 28,067 |
| After (v1.1) | 40 of 40 | 1 of 28,067 |

Unchanged: Account drain only judges transfers and cash-outs, and the generated data has none. The CI baseline (`evaluation/baseline.json`) was not updated, because nothing it measures changed.

## Cold-start blind spot

On the tuning set, 4,468 of 4,473 labelled-fraud transfers and cash-outs (99.9%) came from an account with no earlier transaction at all, and 4,473 (100.0%) from one with too little history for Account drain to judge. FinShield's rules judge each customer against that customer's own history, so they cannot judge these transactions at all. That is why Account drain does not change the numbers above: it never fired on either set, because on PaySim it almost never has anything to compare with.

### An experiment: a bank-wide new-payee signal

`python -m experiments.new_payee_signal` measures a different kind of signal on the tuning set only: a transfer to an account that no one has sent money to in any earlier hour. It needs a memory of every account in the bank, not one customer's history. It is not in the rule registry or the scoring engine, and it changes no score. It has since been built as a shadow-only design, measured on both sets: see "Shadow rule: payee no one has paid before" below.

| Variant | Recall, all fraud | Recall, fraud transfers | Precision | False-positive rate, all | False-positive rate, transfers | Legitimate flagged per fraud caught |
|---|---:|---:|---:|---:|---:|---:|
| A: new payee | 49.74% | 99.82% (2,225 of 2,229) | 3.54% | 1.34% | 12.66% (60,669 of 479,211) | 27 |
| B: new payee and above the usual transfer size | 23.85% | 47.87% (1,067 of 2,229) | 3.31% | 0.69% | 6.50% (31,145 of 479,211) | 29 |

"Usual transfer size" is the median of all transfers in earlier hours. Recall on all fraud counts cash-outs too, which the signal does not look at.

### Why it is not shipped

- **It changes the architecture.** Every FinShield rule reads one customer's own history. This signal needs shared state about every account in the bank, updated as transactions arrive, so a score would depend on other customers' activity and on the order transactions are processed. The stores, replay, shadow mode and evaluation harness all assume the per-customer design.
- **It may be a simulator artifact.** In PaySim, 2,225 of 2,229 transfers labelled fraud go to an account that had never received money. That may be how the simulator generates fraud rather than how fraud behaves: real mule accounts are often older or reused, and nothing here shows that the signal would hold outside the simulator.
- **The false-positive cost is high.** Variant A flags 12.66% of legitimate transfers, about 27 legitimate transfers for each fraud transfer it catches. Variant B halves the false positives but also halves recall, and precision stays near 3.31%.

### What a real bank would use instead

Signals about the account and the session, which PaySim does not have: how old the account is and whether it has completed identity checks (KYC); whether the transfer comes from a new device, a new location or a session that just reset a password or contact details; whether the payee's name matches the account (confirmation of payee); and the receiving account's age and any shared intelligence about mule accounts. These judge a customer with no history by what is known about the account, not by past spending.

## Details: held-out set, v1.1

### Threshold sweep

| Threshold | Recall | Precision | False-positive rate | Caught | Legitimate flagged |
|---:|---:|---:|---:|---:|---:|
| 10 | 4.63% | 85.64% | 0.01% | 173 | 29 |
| 15 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 20 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 25 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 30 (current) | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 35 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 40 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 45 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 50 | 0.00% | 0.00% | 0.00% | 0 | 0 |

### Why the numbers look like this

- **The labelled fraud is account draining.** 100.0% of it is transfers and cash-outs. PaySim's documentation describes the pattern: control of a customer's account is taken, the balance is transferred to another account, and that account cashes it out. FinShield's Account drain rule looks for this, but it judges a customer against their own history, and 3,724 of the 3,724 labelled transfers and cash-outs scored here came from a customer with too little history for it to judge (3,716 with no earlier transaction at all).

- **There is almost no history to compare with.** Only 9,298 customers appear more than once. 99.5% of the missed fraud came from a customer with no earlier transaction at all, and no labelled-fraud transaction had the 5 earlier transactions a profile needs. Without a profile the amount, category, hour, burst and account-drain rules cannot apply, and are reported below as not applicable rather than counted as quiet.

- **Most transactions could not reach the threshold whatever happened.** For 446,987 of 447,661 scored transactions, and 3,728 of 3,736 labelled-fraud ones, the rules that could apply would score below 30 even if every one fired at full strength. Where round amount is the only one, the ceiling is 10 points.

- **Two rules cannot run on PaySim at all:** velocity (PaySim times transactions to the hour, so no earlier transaction can fall inside the rule's 30-minute window); geographic anomaly (PaySim has no location data).

- **Missed transactions that sit in a transfer and cash-out pair:** 3,715 of 3,736 missed (99.4%) have a labelled transfer and cash-out of the same amount in the same hour. That pairing is described here from the labels; no rule reads it, and in PaySim the two halves belong to different customers.

### Most common pattern among missed fraud

**Transfer, no earlier transactions**: 1,865 of 3,736 missed (49.9%).

| Pattern | Missed |
|---|---:|
| Transfer, no earlier transactions | 1,865 |
| Cash out, no earlier transactions | 1,851 |
| Cash out, not scored | 12 |
| Cash out, 1 to 4 earlier transactions | 5 |
| Transfer, 1 to 4 earlier transactions | 3 |

### Rules that fired on caught fraud

No labelled-fraud transaction reached the threshold.

No legitimate transaction reached the threshold.

### Which rules could apply

| Rule | Applicable to |
|---|---|
| Amount anomaly | 0 of 447,661 scored (0.0%) |
| Micro amount | 0 of 447,661 scored (0.0%) |
| Velocity | Not applicable: PaySim times transactions to the hour, so no earlier transaction can fall inside the rule's 30-minute window. |
| Unusual hour | 0 of 447,661 scored (0.0%) |
| Category mismatch | 0 of 447,661 scored (0.0%) |
| Geographic anomaly | Not applicable: PaySim has no location data. |
| Round amount | 447,661 of 447,661 scored (100.0%) |
| Daily spend spike | 674 of 447,661 scored (0.2%) |
| New category burst | 0 of 447,661 scored (0.0%) |
| Account drain | 0 of 447,661 scored (0.0%) |

## How PaySim was mapped

- Only the step, type, amount, origin account, destination account and label columns are read. The balance columns are never read: PaySim's documentation notes that transactions labelled fraud were cancelled, so balances give the label away. PaySim's own flag column is not read either. The label is used only to compute these metrics; rows used as history never carry it.
- Each step is one hour; step 1 is midnight on day 1.
- The origin account is the customer; the destination account is the payee, which is known when the money is sent and is only ever compared with the same customer's earlier payees.
- Type to category: Payment to Retail; Transfer to Cash advance; Cash out to Cash advance; Debit to Cash advance; Cash in to not scored. Cash-in is money arriving, not spending.
- Transfers are transfers; cash-outs and debits (money sent out of the service to a bank account) are cash-outs.
- Profiles (average, spread, usual categories and hours) use only the customer's transactions from earlier hours, and need at least 5. Transactions in the same hour are not counted as earlier, because PaySim does not order them within the hour.
- Not scored: Cash in: money arriving, not spending (127,917), Zero amount (12). Labelled fraud among them would count as missed.

## What this does and does not show

PaySim tests the rules on data they were not designed around, which is its value. It is also synthetic, with a fraud pattern and a customer history shape unlike the card spending FinShield's rules model, so poor numbers here describe that mismatch, not performance on real fraud. Account drain was designed on the tuning set (steps 1 to 400); no rule, weight or threshold was changed after the held-out results were seen.

<!-- shadow-new-payee:start -->

## Shadow rule: payee no one has paid before (bank-wide)

Built as a **shadow-only** design: two rules in `SHADOW_RULES` (`app/rules.py`), never in the live registry. Live decisions are unchanged: in every run below, the live and shadow scores differ only on rows where a shadow rule fired (0 rows otherwise on the held-out set).

- **Enrichment, not rule logic.** Before scoring, `app/enrichment.py` sets `destination_first_seen` on each transaction: true when no row in an earlier step sent money to that destination. Rules read that field and never see bank-wide state. Stores save it on the transaction and in each audit record, and replay uses the recorded value instead of recomputing it.
- **Large transfer for a new customer** (20 points, cannot flag alone): a transfer from a customer with fewer than 10 earlier transactions, at or above the peer baseline.
- **Payee no one has paid before** (15 points, never fires alone): a transfer that is large for the customer (Amount anomaly's test with 10 or more earlier transactions, the peer baseline with fewer) to a destination seen for the first time. Together the two reach 35, above the review threshold of 30.

### Peer baseline

"Similar customers" are customers with fewer than 10 earlier transactions at the time, the only similarity PaySim allows (it has no customer attributes). The baseline is the nearest-rank percentile of their 481,440 transfer amounts on **tuning steps 1 to 400 only**, computed without reading fraud labels and frozen in `evaluation/paysim_peer_baseline.json` before any shadow rule was measured. The 95th percentile is the design; the 90th and 99th are reported on the tuning set only, for sensitivity, and were not chosen between using held-out data.

| Percentile | Amount |
|---:|---:|
| 90th | 1,802,151.79 |
| 95th | 2,695,518.75 |
| 99th | 10,000,000.00 |

The 99th percentile is exactly 10,000,000.00 because PaySim caps a single transfer at that amount, so that baseline only catches transfers at the cap.

### Tuning set (steps 1 to 400)

| Registry | Fraud caught (recall) | Precision | Legitimate flagged, all (rate) | Legitimate transfers flagged (rate) |
|---|---:|---:|---:|---:|
| Live rules (without the signal) | 0 of 4,477 (0.00%) | 0.00% | 0 of 4,511,186 (0.000%) | 0 of 479,211 (0.000%) |
| With the signal, 90th percentile baseline (sensitivity) | 492 of 4,477 (10.99%) | 5.27% | 8,844 of 4,511,186 (0.196%) | 8,844 of 479,211 (1.846%) |
| With the signal, 95th percentile baseline (design) | 340 of 4,477 (7.59%) | 5.79% | 5,536 of 4,511,186 (0.123%) | 5,536 of 479,211 (1.155%) |
| With the signal, 99th percentile baseline (sensitivity) | 57 of 4,477 (1.27%) | 1.88% | 2,973 of 4,511,186 (0.066%) | 2,973 of 479,211 (0.620%) |

### Held-out set (steps 401 onward), scored once

The shadow design was frozen in `evaluation/paysim_shadow_freeze.json` on 2026-12-22 (shadow registry `96b0b336bcbcb346`, live `3ac516cf0952fe35`) and scored on the held-out set once, on 2026-12-22.

| Registry | Fraud caught (recall) | Precision | Legitimate flagged, all (rate) | Legitimate transfers flagged (rate) |
|---|---:|---:|---:|---:|
| Live rules (without the signal) | 0 of 3,736 (0.00%) | 0.00% | 0 of 443,937 (0.000%) | 0 of 49,601 (0.000%) |
| With the signal (95th percentile) | 311 of 3,736 (8.32%) | 59.46% | 212 of 443,937 (0.048%) | 212 of 49,601 (0.427%) |

### Acceptance criteria (fixed before measuring)

- Held-out recall improves on the live rules: **yes** (311 caught against 0).
- False-positive rate over all legitimate held-out transactions at most 0.1%: **yes**, 212 of 443,937 (0.048%). Among legitimate transfers: 212 of 49,601 (0.427%).
- **Verdict: meets both criteria.** Either way it stays in shadow mode: meeting them makes it a candidate, not a live rule.

### Read this before trusting the verdict

- **The same design fails the limit on the tuning set:** 5,536 of 4,511,186 legitimate tuning transactions flagged (0.123%, above 0.1%). The held-out pass comes partly from the held-out period itself: it has far fewer legitimate transfers (49,601 against 479,211 on tuning) and a much higher share of fraud, so precision is 59.46% on held-out against 5.79% on tuning. One held-out period is not evidence that the rate would stay under the limit at a bank.
- **Without the signal** means the live registry at the time of the freeze (`3ac516cf0952fe35`), scored in the same pass. It is newer than the v1.1 registry in the tables above, and on the held-out set it also catches nothing.
- **A refused attempt on 2026-12-22:** The harness's held-out gate was given the v1.1 PaySim freeze (a4d318e74a7a8a38) instead of this freeze's live version (3ac516cf0952fe35) and refused before reading any row. It read 0 held-out rows; the freeze file keeps the record.


### Why some of the gain may be a simulator artifact

PaySim generates a fresh destination for every fraud: 1,868 of 1,868 fraud transfers on the held-out set went to a destination never seen before, against 5,677 of 49,601 legitimate transfers. Real mule accounts are often older or reused, so a bank should expect this signal to separate fraud far less well than it does here.

<!-- shadow-new-payee:end -->

## Graph signals on PaySim: not built, and why

Measured on the **tuning steps only** (1 to 400), before any rule was designed. The held-out set was not read.
Fan-in is the number of distinct accounts that sent money to the destination in the 24 steps before.

| Feature | Fraud | Legitimate |
|---|---:|---:|
| Transfer to a destination with 2 or more senders in the prior 24 hours | 3 of 2,229 (0.1%) | 174,114 of 479,211 (36.3%) |
| Cash-out to a destination with 2 or more senders in the prior 24 hours | 490 of 2,248 (21.8%) | 663,130 of 2,045,848 (32.4%) |
| Sender itself received money in the prior 24 hours (receive, then send on) | 0 of 4,477 | 169 of 2,524,059 |
| Transfer to a destination no one had paid before | 2,225 of 2,229 | 60,669 of 479,211 |

A transfer's destination sent money onward in the same or the next step 12 times out of 469,441 transfers, fraud
and legitimate together.

- **Fan-in points the wrong way.** Mule accounts are supposed to collect money from many senders; PaySim's fraud
  transfers go to accounts with no other senders, while a third of legitimate transfers go to busy accounts.
- **There are no onward chains.** PaySim does not link a fraud transfer to the cash-out that follows it: the cash-out
  comes from a different, also fresh account. "The recipient sends the money on" is never visible, and it would not be
  usable anyway when the transfer is scored, since it depends on later transactions.
- **Newness is the only signal**, and it is already measured as the shadow rule *Payee no one has paid before* above.

So no graph rule was built: tuning one would re-measure the new-payee signal under another name, and spend the
held-out set doing it. A dataset with real mule structure (many victims paying shared accounts that then pay out)
is needed to test graph detection.

