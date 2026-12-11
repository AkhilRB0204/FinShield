# Tuning proposal

**Nothing worth changing.** The current weights stay as they are; this is a valid outcome.

No candidate improved the tuning seeds, so none went on to held-out data. On the tuning seeds the current weights already score 24 of 24 episodes (100.0%), 0 of 16830 false positives.

## Results

| Data | Current weights | Proposed weights |
|---|---|---|
| **Held-out seeds 2026, 99** (decides) | 16 of 16 episodes (100.0%), 1 of 11237 false positives | no candidate |
| **PaySim** (held out, decides) | 0 of 8213 labelled fraud (0.00%), 0 of 4955123 false positives | not reached |
| Tuning seeds 42, 7, 1234 (searched) | 24 of 24 episodes (100.0%), 0 of 16830 false positives | no candidate |

## How this was decided

- Search: offline search. 612 candidates tried; none improved the tuning seeds.
- Tuning seeds 42, 7, 1234 steer the search. Held-out seeds 2026, 99 and PaySim decide: recall must not drop, false positives must not rise, and at least one must improve.
- Only weights change. The review threshold stays at 30.
- A proposal must also keep every test passing; it is checked in a separate test process with the weights applied in memory. Not run: no candidate reached it.
