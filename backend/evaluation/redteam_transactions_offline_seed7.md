# Red-team report: transactions (offline, seed 7)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

Episodes come from generator datasets 7, 8, 9, 10, 11. Each tactic keeps the amount stolen the same or greater. A variant *evades* when none of its transactions reaches the review threshold (30). Dollars evaded add up every evading variant, so one episode can count under several tactics.

## Evasion rates

**Overall:** 43 of 186 variants evaded (23.1%), $30,068.18 stolen across the variants that evaded. Unmodified, 40 of 40 episodes were caught; all were rewritten.

| Tactic | Variants | Evaded | Evasion rate | Dollars evaded |
|---|---:|---:|---:|---:|
| Split amounts | 29 | 0 | 0.0% | $0.00 |
| Spread beyond velocity window | 29 | 0 | 0.0% | $0.00 |
| Usual hours and categories | 38 | 1 | 2.6% | $900.00 |
| Stay within plausible distance | 10 | 1 | 10.0% | $206.94 |
| Avoid round amounts | 11 | 0 | 0.0% | $0.00 |
| Spread across days | 29 | 1 | 3.5% | $700.00 |
| All tactics combined | 40 | 40 | 100.0% | $28,261.24 |

| Episode pattern | Variants | Evaded | Evasion rate | Dollars evaded |
|---|---:|---:|---:|---:|
| Large purchase | 30 | 10 | 33.3% | $13,600.40 |
| Card testing | 40 | 10 | 25.0% | $189.15 |
| Distant location | 57 | 11 | 19.3% | $5,023.03 |
| Gift card run | 59 | 12 | 20.3% | $11,255.60 |

## Most informative misses

### 1. Gift card run: Usual hours and categories

- Customer 003 (dataset 11): $900.00 across 5 transactions (originally $900.00)
- Highest score: 29.33, below 30
- Indicators on that transaction: Amount anomaly, Daily spend spike and Round amount
- Indicators the original episode had that no variant transaction triggered: Category mismatch and New category burst
- Suggested fix (not applied): It no longer triggered Category mismatch and New category burst. Ordinary hours and categories leave only spend-based signals; weigh a first purchase at a merchant never used before.

### 2. Gift card run: Spread across days

- Customer 006 (dataset 8): $700.00 across 5 transactions (originally $700.00)
- Highest score: 24, below 30
- Indicators on that transaction: Category mismatch and Round amount
- Indicators the original episode had that no variant transaction triggered: Daily spend spike, New category burst and Velocity
- Suggested fix (not applied): It no longer triggered Daily spend spike, New category burst and Velocity. Add a multi-day window (for example, 7-day spending against the usual week) to catch slow drains.

### 3. Distant location: Stay within plausible distance

- Customer 012 (dataset 8): $206.94 across 1 transaction (originally $206.94)
- Highest score: 14.86, below 30
- Indicators on that transaction: Amount anomaly
- Indicators the original episode had that no variant transaction triggered: Geographic anomaly
- Suggested fix (not applied): It no longer triggered Geographic anomaly. Distances under the geographic minimum go unnoticed; consider a never-seen-before city at shorter range.

### 4. Large purchase: All tactics combined

- Customer 014 (dataset 7): $1,837.92 across 8 transactions (originally $1,837.92)
- Highest score: 13.48, below 30
- Indicators on that transaction: Daily spend spike
- Indicators the original episode had that no variant transaction triggered: Amount anomaly and Category mismatch
- Suggested fix (not applied): It no longer triggered Amount anomaly and Category mismatch. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 5. Gift card run: All tactics combined

- Customer 021 (dataset 9): $1,350.57 across 9 transactions (originally $1,350.00)
- Highest score: 12.2, below 30
- Indicators on that transaction: Multi-day spending
- Indicators the original episode had that no variant transaction triggered: Amount anomaly, Category mismatch, Daily spend spike, New category burst, Round amount and Velocity
- Suggested fix (not applied): It no longer triggered Amount anomaly, Category mismatch, Daily spend spike, New category burst, Round amount and Velocity. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 6. Distant location: All tactics combined

- Customer 022 (dataset 7): $1,309.00 across 7 transactions (originally $1,309.00)
- Highest score: 0, below 30
- Indicators on that transaction: none
- Indicators the original episode had that no variant transaction triggered: Amount anomaly, Category mismatch, Daily spend spike, Geographic anomaly and New category burst
- Suggested fix (not applied): It no longer triggered Amount anomaly, Category mismatch, Daily spend spike, Geographic anomaly and New category burst. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 7. Card testing: All tactics combined

- Customer 012 (dataset 9): $26.24 across 3 transactions (originally $26.24)
- Highest score: 22, below 30
- Indicators on that transaction: Micro amount
- Indicators the original episode had that no variant transaction triggered: Unusual hour and Velocity
- Suggested fix (not applied): It no longer triggered Unusual hour and Velocity. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 8. Large purchase: All tactics combined

- Customer 005 (dataset 9): $1,522.41 across 9 transactions (originally $1,522.41)
- Highest score: 10.52, below 30
- Indicators on that transaction: Multi-day spending
- Indicators the original episode had that no variant transaction triggered: Amount anomaly and Category mismatch
- Suggested fix (not applied): It no longer triggered Amount anomaly and Category mismatch. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 9. Large purchase: All tactics combined

- Customer 008 (dataset 8): $1,486.37 across 10 transactions (originally $1,486.37)
- Highest score: 10.7, below 30
- Indicators on that transaction: Multi-day spending
- Indicators the original episode had that no variant transaction triggered: Amount anomaly and Category mismatch
- Suggested fix (not applied): It no longer triggered Amount anomaly and Category mismatch. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 10. Large purchase: All tactics combined

- Customer 012 (dataset 10): $1,471.31 across 17 transactions (originally $1,471.31)
- Highest score: 11.16, below 30
- Indicators on that transaction: Multi-day spending
- Indicators the original episode had that no variant transaction triggered: Amount anomaly and Category mismatch
- Suggested fix (not applied): It no longer triggered Amount anomaly and Category mismatch. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

## Regression tests

7 distinct evasions are recorded in `tests/redteam_transaction_evasions.json` and run by `tests/test_redteam_regressions.py` as expected failures. When a rule change catches one, the next run at seed 42 moves it to `tests/redteam_transaction_caught.json`, where it runs as an ordinary test that must stay caught.
