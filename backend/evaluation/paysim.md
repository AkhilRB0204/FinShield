# FinShield transaction rules on PaySim

PaySim is a public synthetic mobile-money dataset. This evaluation scored all 6,362,620 rows (4,963,320 scored after the exclusions below). It was run with `python -m app.external_eval`; nothing was tuned on it.

## Results at the current threshold

At the review threshold of 30:

| Measure | Value |
|---|---:|
| Labelled fraud | 8,213 |
| Caught (recall) | 0 (0.00%) |
| Flagged transactions that were labelled fraud (precision) | 0.00% |
| Legitimate transactions flagged (false-positive rate) | 0 of 4,955,123 (0.00%) |

## Threshold sweep

| Threshold | Recall | Precision | False-positive rate | Caught | Legitimate flagged |
|---:|---:|---:|---:|---:|---:|
| 10 | 3.49% | 8.57% | 0.06% | 287 | 3,060 |
| 15 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 20 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 25 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 30 (current) | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 35 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 40 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 45 | 0.00% | 0.00% | 0.00% | 0 | 0 |
| 50 | 0.00% | 0.00% | 0.00% | 0 | 0 |

## Why the numbers look like this

- **The labelled fraud is account draining that FinShield has no rule for.** 100.0% of it is transfers and cash-outs. PaySim's documentation describes the pattern: control of a customer's account is taken, the balance is transferred to another account, and that account cashes it out. FinShield has no rule for an account emptied by a transfer followed by a cash-out; its rules compare each customer with their own spending history.

- **There is almost no history to compare with.** Only 9,298 customers appear more than once. 99.6% of the missed fraud came from a customer with no earlier transaction at all, and no labelled-fraud transaction had the 5 earlier transactions a profile needs. Without a profile the amount, category, hour and burst rules cannot apply, and are reported below as not applicable rather than counted as quiet.

- **Most transactions could not reach the threshold whatever happened.** For 4,961,426 of 4,963,320 scored transactions, and 8,204 of 8,213 labelled-fraud ones, the rules that could apply would score below 30 even if every one fired at full strength. Where round amount is the only one, the ceiling is 10 points.

- **Two rules cannot run on PaySim at all:** velocity (PaySim times transactions to the hour, so no earlier transaction can fall inside the rule's 30-minute window); geographic anomaly (PaySim has no location data).

- **Missed transactions that sit in a transfer and cash-out pair:** 8,153 of 8,213 missed (99.3%) have a labelled transfer and cash-out of the same amount in the same hour. That pairing is described here from the labels; no rule reads it.

## Most common pattern among missed fraud

**Cash out, no earlier transactions**: 4,094 of 8,213 missed (49.8%).

| Pattern | Missed |
|---|---:|
| Cash out, no earlier transactions | 4,094 |
| Transfer, no earlier transactions | 4,090 |
| Cash out, not scored | 16 |
| Transfer, 1 to 4 earlier transactions | 7 |
| Cash out, 1 to 4 earlier transactions | 6 |

## Rules that fired on caught fraud

No labelled-fraud transaction reached the threshold.

No legitimate transaction reached the threshold.

## Which rules could apply

| Rule | Applicable to |
|---|---|
| Amount anomaly | 0 of 4,963,320 scored (0.0%) |
| Micro amount | 0 of 4,963,320 scored (0.0%) |
| Velocity | Not applicable: PaySim times transactions to the hour, so no earlier transaction can fall inside the rule's 30-minute window. |
| Unusual hour | 0 of 4,963,320 scored (0.0%) |
| Category mismatch | 0 of 4,963,320 scored (0.0%) |
| Geographic anomaly | Not applicable: PaySim has no location data. |
| Round amount | 4,963,320 of 4,963,320 scored (100.0%) |
| Daily spend spike | 1,894 of 4,963,320 scored (0.0%) |
| New category burst | 0 of 4,963,320 scored (0.0%) |

## How PaySim was mapped

- Only the step, type, amount, origin account and label columns are read. The balance columns are never read: PaySim's documentation notes that fraudulent transactions were cancelled, so balances give the label away. PaySim's own flag column is not read either. The label is used only to compute these metrics.
- Each step is one hour; step 1 is midnight on day 1.
- The origin account is the customer.
- Type to category: Payment to Retail; Transfer to Cash advance; Cash out to Cash advance; Debit to Cash advance; Cash in to not scored. Cash-in is money arriving, not spending.
- Profiles (average, spread, usual categories and hours) use only the customer's transactions from earlier hours, and need at least 5. Transactions in the same hour are not counted as earlier, because PaySim does not order them within the hour.
- Not scored: Cash in: money arriving, not spending (1,399,284), Zero amount (16). Labelled fraud among them would count as missed.

## What this does and does not show

PaySim tests the rules on data they were not designed around, which is its value. It is also synthetic, with a fraud pattern and a customer history shape unlike the card spending FinShield's rules model, so poor numbers here describe that mismatch, not performance on real fraud. No rule, weight or threshold was changed in response to these results.
