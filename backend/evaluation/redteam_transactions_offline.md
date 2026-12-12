# Red-team report: transactions (offline, seed 42)

> **Synthetic test data.** Everything below was generated to test FinShield's detectors, using links on example.com, fictional 555-01xx phone numbers and invented names. The red team only reports: it never changes a rule, weight or threshold, and every suggested fix below is a proposal that has not been applied.

Episodes come from generator datasets 42, 43, 44, 45, 46. Each tactic keeps the amount stolen the same or greater. A variant *evades* when none of its transactions reaches the review threshold (30). Dollars evaded add up every evading variant, so one episode can count under several tactics.

## Evasion rates

**Overall:** 46 of 171 variants evaded (26.9%), $29,278.24 stolen across the variants that evaded. Unmodified, 39 of 40 episodes were caught; only those were rewritten. Missed with no tactic at all: Customer 024 in dataset 44 (distant location, $186.75, highest score 25.94).

| Tactic | Variants | Evaded | Evasion rate | Dollars evaded |
|---|---:|---:|---:|---:|
| Split amounts | 29 | 0 | 0.0% | $0.00 |
| Spread beyond velocity window | 24 | 1 | 4.2% | $21.53 |
| Usual hours and categories | 35 | 2 | 5.7% | $60.13 |
| Stay within plausible distance | 9 | 2 | 22.2% | $378.10 |
| Avoid round amounts | 10 | 0 | 0.0% | $0.00 |
| Spread across days | 25 | 2 | 8.0% | $60.13 |
| All tactics combined | 39 | 39 | 100.0% | $28,758.35 |

| Episode pattern | Variants | Evaded | Evasion rate | Dollars evaded |
|---|---:|---:|---:|---:|
| Large purchase | 30 | 10 | 33.3% | $13,667.40 |
| Card testing | 40 | 15 | 37.5% | $410.75 |
| Distant location | 42 | 11 | 26.2% | $4,695.09 |
| Gift card run | 59 | 10 | 17.0% | $10,505.00 |

## Most informative misses

### 1. Distant location: Stay within plausible distance

- Customer 023 (dataset 42): $209.71 across 1 transaction (originally $209.71)
- Highest score: 27.3, below 30
- Indicators on that transaction: Amount anomaly and Daily spend spike
- Indicators the original episode had that no variant transaction triggered: Geographic anomaly
- Suggested fix (not applied): It no longer triggered Geographic anomaly. Distances under the geographic minimum go unnoticed; consider a never-seen-before city at shorter range.

### 2. Card testing: Usual hours and categories

- Customer 024 (dataset 46): $38.60 across 4 transactions (originally $38.60)
- Highest score: 18.75, below 30
- Indicators on that transaction: Velocity
- Indicators the original episode had that no variant transaction triggered: Category mismatch, New category burst and Unusual hour
- Suggested fix (not applied): It no longer triggered Category mismatch, New category burst and Unusual hour. Ordinary hours and categories leave only spend-based signals; weigh a first purchase at a merchant never used before.

### 3. Card testing: Spread across days

- Customer 024 (dataset 46): $38.60 across 4 transactions (originally $38.60)
- Highest score: 24.2, below 30
- Indicators on that transaction: Unusual hour and Category mismatch
- Indicators the original episode had that no variant transaction triggered: New category burst and Velocity
- Suggested fix (not applied): It no longer triggered New category burst and Velocity. Add a multi-day window (for example, 7-day spending against the usual week) to catch slow drains.

### 4. Card testing: Spread beyond velocity window

- Customer 017 (dataset 44): $21.53 across 4 transactions (originally $21.53)
- Highest score: 16.2, below 30
- Indicators on that transaction: Unusual hour
- Indicators the original episode had that no variant transaction triggered: Velocity
- Suggested fix (not applied): It no longer triggered Velocity. Add a second, longer velocity window (for example, several purchases within 3 hours) alongside the 30-minute one.

### 5. Large purchase: All tactics combined

- Customer 018 (dataset 43): $1,744.59 across 7 transactions (originally $1,744.59)
- Highest score: 0, below 30
- Indicators on that transaction: none
- Indicators the original episode had that no variant transaction triggered: Amount anomaly and Category mismatch
- Suggested fix (not applied): It no longer triggered Amount anomaly and Category mismatch. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 6. Gift card run: All tactics combined

- Customer 008 (dataset 44): $1,450.00 across 24 transactions (originally $1,450.00)
- Highest score: 0, below 30
- Indicators on that transaction: none
- Indicators the original episode had that no variant transaction triggered: Amount anomaly, Category mismatch, Daily spend spike, New category burst and Round amount
- Suggested fix (not applied): It no longer triggered Amount anomaly, Category mismatch, Daily spend spike, New category burst and Round amount. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 7. Distant location: All tactics combined

- Customer 011 (dataset 45): $1,433.13 across 6 transactions (originally $1,433.13)
- Highest score: 0, below 30
- Indicators on that transaction: none
- Indicators the original episode had that no variant transaction triggered: Amount anomaly, Category mismatch and Daily spend spike
- Suggested fix (not applied): It no longer triggered Amount anomaly, Category mismatch and Daily spend spike. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 8. Card testing: All tactics combined

- Customer 020 (dataset 45): $42.26 across 5 transactions (originally $42.26)
- Highest score: 22, below 30
- Indicators on that transaction: Micro amount
- Indicators the original episode had that no variant transaction triggered: Category mismatch, New category burst, Unusual hour and Velocity
- Suggested fix (not applied): It no longer triggered Category mismatch, New category burst, Unusual hour and Velocity. Each piece looks ordinary on its own; add a multi-day spend window and merchant novelty so the pattern adds up.

### 9. Distant location: Stay within plausible distance

- Customer 014 (dataset 45): $168.39 across 1 transaction (originally $168.39)
- Highest score: 0, below 30
- Indicators on that transaction: none
- Indicators the original episode had that no variant transaction triggered: Geographic anomaly
- Suggested fix (not applied): It no longer triggered Geographic anomaly. Distances under the geographic minimum go unnoticed; consider a never-seen-before city at shorter range.

### 10. Card testing: Usual hours and categories

- Customer 017 (dataset 44): $21.53 across 4 transactions (originally $21.53)
- Highest score: 18.75, below 30
- Indicators on that transaction: Velocity
- Indicators the original episode had that no variant transaction triggered: Unusual hour
- Suggested fix (not applied): It no longer triggered Unusual hour. Ordinary hours and categories leave only spend-based signals; weigh a first purchase at a merchant never used before.

## Regression tests

8 distinct evasions are recorded in `tests/redteam_transaction_evasions.json` and run by `tests/test_redteam_regressions.py` as expected failures. When a rule change catches one, the next run at seed 42 moves it to `tests/redteam_transaction_caught.json`, where it runs as an ordinary test that must stay caught.
