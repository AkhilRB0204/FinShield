# FinShield design system: an evidence trail

Tokens live in [`src/styles/tokens.css`](src/styles/tokens.css). Use them. Do not add a color,
radius, shadow or animation without changing this document first.

## The organizing idea

Other fraud products show an opaque probability. FinShield's score is **built from visible
evidence**: every point comes from a named indicator with a written reason. The interface makes
that physical. A score is never just displayed; it is **assembled** from its indicators in front
of the reader.

So there is exactly one bold element, the **score build-up** (see below). Everything else is
quiet: flat surfaces, hairlines, ink on fog, and space.

## Color

Cool and calm. Ledger blue is the only interactive color. The risk scale appears **only** to
say how risky something is; a risk color used for anything else is a bug.

```css
:root {
  /* Surfaces and text */
  --fog: #eef1f3;        /* page background */
  --white: #ffffff;      /* surfaces: panels, tables, inputs, the score bar track */
  --ink: #14212b;        /* primary text. 16.4:1 on white, 14.4:1 on fog */
  --graphite: #5a6872;   /* secondary text. 5.7:1 on white, 5.1:1 on fog */
  --rule: #d5dce1;       /* dividers only. 1.4:1, never text, never a control's only boundary */
  --line-strong: #7a8791;/* control borders. 3.7:1 on white, 3.3:1 on fog (3:1 for UI parts) */

  /* Interactive */
  --ledger: #2b4c7e;       /* links, primary buttons, focus ring, selection. 8.6:1 on white */
  --ledger-strong: #1f3a63;/* primary button hover/pressed. White text 11.4:1 */
  --ledger-tint: #e3e9f1;  /* selected row / current nav item. Ledger text 7.1:1, ink 13.4:1 */

  /* Risk: fills and marks (bar segments, swatches, point bars) */
  --risk-low: #2f7f79;      /* 4.7:1 on white */
  --risk-medium: #b9821c;   /* 3.4:1 on white, 2.95:1 on fog: fills sit on white only */
  --risk-high: #c0532b;     /* 4.7:1 on white */
  --risk-critical: #9e1f3a; /* 7.8:1 on white */

  /* Risk: text. Use these when a level name is set in color */
  --risk-low-text: #2a716c;      /* 5.7:1 white, 5.0:1 fog */
  --risk-medium-text: #8a5f0f;   /* 5.6:1 white, 5.0:1 fog */
  --risk-high-text: #a8441f;     /* 6.0:1 white, 5.3:1 fog */
  --risk-critical-text: #9e1f3a; /* 7.8:1 white, 6.8:1 fog */
}
```

### Contrast audit (WCAG 2.2 AA: 4.5:1 text, 3:1 large text and UI graphics)

| Pair                                   | Ratio | Verdict                                              |
| -------------------------------------- | ----- | ---------------------------------------------------- |
| Ink on white / fog                     | 16.4 / 14.4 | Pass                                           |
| Graphite on white / fog                | 5.7 / 5.1   | Pass                                           |
| Ledger on white / fog                  | 8.6 / 7.6   | Pass                                           |
| White on ledger (primary button)       | 8.6         | Pass                                           |
| Rule on white (as a control border)    | 1.4         | **Fail**, so controls use `--line-strong` (3.7)  |
| Medium #B9821C as text on white        | 3.4         | **Fail**, so text uses `--risk-medium-text` (5.6) |
| Medium as a fill on fog                | 2.95        | **Fail**, so the score bar track and point bars sit on white |
| Low #2F7F79 / High #C0532B as text on fog | 4.2 / 4.1 | **Fail**, so text uses the `-text` variants     |
| Low / High as fills on white           | 4.7 / 4.7   | Pass                                           |
| Critical as text on white / fog        | 7.8 / 6.8   | Pass                                           |

Rules that follow:

- A risk level is always **written out** ("High risk"), with a small square swatch beside it.
  Color is never the only carrier of severity.
- Low risk is teal, not green, and its label is "Low risk", never "Safe" or "Clear".
- Risk fills go on white. The score bar, point bars and swatches never sit directly on fog.

## Type

One family: **Archivo**, variable in weight and width, self-hosted from
`@fontsource-variable/archivo` (imported once in `main.jsx`). Browsers fetch only the Latin
file, 88 kB. Headings use an expanded width (`font-stretch: var(--stretch-heading)`, 120%);
body text stays at 100%. Nothing loads from Google: the CSP in `vercel.json` is
`style-src 'self'; font-src 'self'`. `font-variant-numeric: tabular-nums` is set on `html`,
so every number (amounts, scores, points, timestamps, counts) is tabular.

```css
:root {
  --font: "Archivo Variable", "Archivo", system-ui, -apple-system, "Segoe UI", sans-serif;

  /*                size / line-height     weight  use */
  --text-score:   3.5rem;   /* 56 / 60      600   the final score numeral only */
  --text-title:   2rem;     /* 32 / 40      600   page title, one per page (h1) */
  --text-heading: 1.375rem; /* 22 / 30      600   section heading (h2) */
  --text-body:    1rem;     /* 16 / 26      400   body, controls, explanations */
  --text-small:   0.875rem; /* 14 / 20      400/500 labels, table cells, bar labels, help text */

  --leading-tight: 1.2;
  --leading-body: 1.625;
  --leading-small: 1.43;
  --measure: 66ch; /* explanations and running text: about 70 characters */
}
@media (max-width: 720px) {
  :root { --text-score: 2.75rem; --text-title: 1.625rem; --text-heading: 1.25rem; }
}
```

- Four steps plus the score numeral. A sub-heading inside a panel (h3) is `--text-body` at 600,
  not a fifth size.
- **Sentence case everywhere.** No `text-transform`, no letter-spacing, no small labels
  floating above headings ("eyebrows"), no arrows or chevrons appended to button text, no
  metadata joined by middle dots or slashes. Each value gets its own labelled field or column.
- Scores and points are shown to one decimal place, exactly as the API sends them, never
  recomputed. Whether something is flagged comes from `flagged_for_review`, never from comparing
  a displayed number with the threshold.

## Space, shape and depth

```css
:root {
  --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px;
  --space-5: 24px; --space-6: 32px; --space-7: 48px; --space-8: 72px;

  --content-max: 1120px;  /* page column */
  --gutter: var(--space-6);  /* 16px at <= 720px */
  --tap: 44px;            /* minimum tap target */

  /* Radius by hierarchy: the bigger the container, the softer the corner */
  --radius-panel: 6px;    /* the evidence panel, the orbit panel, page-level plates */
  --radius-surface: 4px;  /* secondary surfaces: form section, table wrapper, list groups */
  --radius-control: 3px;  /* buttons, inputs, selects, chips */
  --radius-mark: 1px;     /* bar ends, swatches, point bars */

  /* Depth: plate seams, not shadows. A hairline edge and, 3px inside it, a faint
     second line, like the avatar's armour plates. Flat: nothing is blurred. */
  --plate: inset 0 0 0 3px var(--white), inset 0 0 0 4px var(--seam-line);
  --hairline: 1px solid var(--rule);
  --focus-ring: 2px solid var(--ledger);
  --focus-offset: 2px;
}
```

- **Plates, not shadows.** White surfaces on fog have a hairline edge and an inset seam
  (`--plate`). Nothing in the app has a soft or blurred shadow.
- The page is a single column of up to 1120px on fog, with a top bar. Sections are separated by
  `--space-7` of fog, not by boxes. White surfaces appear only where there is something to
  read or operate.
- Explanations and running text are capped at `--measure`.
- Left-aligned throughout, except numeric table columns, which are right-aligned so decimals
  line up.

## The score build-up (the signature element)

One horizontal bar that **fills segment by segment**, one segment per indicator.

**Scale.** The track spans `0` to `max(breakdown.max_score, breakdown.uncapped_score)`.
Normally that is 0–100.

**Segments.** One per triggered indicator, in the API's order (most points first), then
"Compound bonus" when `breakdown.compound_bonus > 0`. Each is as wide as its **true** points.
Segments share the assessment's risk color and are separated by a 2px white gap. Each is
labelled under the bar with its points ("35.0"); the names are in the ranked list directly
below, in the same order, and in the visually hidden list. A label too narrow for its segment
moves to a leader-lined row below. Numbers are never truncated.

**Threshold.** A fixed 1px ink tick at `breakdown.review_threshold`, extending 6px above and
below the track, labelled "Review threshold 30.0" in `--text-small`. It never moves and never
animates.

**Cap.** When `breakdown.capped` is true:
- a 1px ink dashed line marks `breakdown.cap`;
- segments up to the cap are solid; the part past the cap is the same risk color at 25%
  opacity (the **overflow**), so the bar shows exactly what was thrown away;
- a note under the bar in `--text-small`, graphite: "Capped at 45.0 from 67.3" (`cap`,
  `uncapped_score`).
This replaces the old approach of shrinking every segment to fit.

**End.** The final score numeral (`--text-score`) sits at the left of the panel above the bar,
with the level written out and a swatch. It appears when the fill reaches the score. It does not
count up: the number shown is always the engine's number.

**Motion.** One continuous fill, left to right, 600ms, `cubic-bezier(0.2, 0, 0, 1)`
(`--build-duration`, `--build-easing`), implemented as a `clip-path: inset(0 X 0 0)` animation
on the segment row, so segments appear in order as the fill passes them. Each segment's points
label fades in (120ms) as the fill reaches it. The overflow fades in during the last 120ms. The
numeral appears at 600ms. It plays when a result arrives or changes, not on scroll or revisit.

**Reduced motion.** Under `prefers-reduced-motion: reduce`, everything renders in its final
state at once.

**Accessibility.** A visually hidden ordered list repeats each indicator and its points, the
bonus, the cap note and the final score. The bar itself is `aria-hidden`.

## Motion (everything else)

Motion only where it answers an action or explains a change.

| Moment                         | Motion                                              | Token                |
| ------------------------------ | --------------------------------------------------- | -------------------- |
| Score build-up                 | As above                                            | `--build-duration` 600ms |
| A section expands or collapses | Height via `grid-template-rows: 0fr → 1fr`, 180ms   | `--expand-duration`  |
| Button press / hover           | Background and border color, 120ms                  | `--press-duration`   |

Nothing else moves: no fade-and-slide-up on sections, no hover lift on cards or rows, no
shimmer on skeletons, no spinners, no counting numbers. All three tokens drop to 0ms under
`prefers-reduced-motion: reduce`.

## Interaction and access

- Visible focus everywhere: a 2px ledger outline, offset 2px, via `:focus-visible`. Never
  `outline: none` without a replacement.
- Every tap target is at least 44px tall (buttons, nav links, table row links, example
  buttons, disclosure toggles).
- At 375px every page works without horizontal page scroll. Wide tables scroll inside their own
  wrapper (`overflow-x: auto`, with a visible scrollbar and the first column sticky).

## Copy

Plain, specific and in sentence case. Buttons say what they do ("Analyze transaction", "Save
review"). Errors say what happened and what to do: "The transaction could not be scored because
the server did not respond. Try again in a minute." The repository `CLAUDE.md` rules apply to
every string: no snake_case identifiers (map them to labels), and never say something is fraud.

**Cold start.** When a request has gone unanswered for 3 seconds, show above the content:
"Waking up the server (free hosting sleeps when idle), usually 30-60 seconds." Reads (GET)
retry automatically on a network failure, timeout or 502/503/504 after 3s, 6s and 10s, then
every 10s, for up to 90s (`api.js`), and then show an error with a "Try again" button. Writes
never retry, so nothing is sent twice.

## Wireframes

### Top bar and customer strip (all pages)

The demo customer picker and their profile sit in a strip under the top bar. At 375px the
profile folds into a "Customer profile" disclosure.

```
Desktop
┌───────────────────────────────────────────────────────────────────────────────┐
│ FinShield   Home  Dashboard  Transactions  Analyze  Screen  Ask   Customer 009 ▾│
└───────────────────────────────────────────────────────────────────────────────┘
  current item: ledger text on ledger-tint, radius-control. No underline bar.

375px
┌─────────────────────────────────────┐
│ FinShield                 [ Menu ]  │   Menu opens a full-width list (44px rows),
└─────────────────────────────────────┘   with the customer picker at the bottom.
```

### Analyze: desktop, 1280px

```
 fog ─────────────────────────────────────────────────────────────────────────────
  Analyze a transaction                                              ← title 32
  Score a purchase against Customer 009's usual amounts, places and hours.  graphite

  Try an example   [ Card testing ]  [ Gift cards at 2am ]  [ Ordinary groceries ]
                   └ secondary buttons, radius-control, 44px

 ┌ white, radius-surface, hairline ───────────────────────────────────────────────┐
 │ Merchant                  Amount (USD)          Category                       │
 │ [______________________]  [__________]          [ Gift cards           ▾ ]     │
 │ Date and time             City                                                 │
 │ [ 2026-12-22  01:53    ]  [ Seattle         ]                                  │
 │ ▸ Location coordinates (optional)    ← expands, 180ms                          │
 │                                                       [ Analyze transaction ]  │
 └────────────────────────────────────────────────────────────────────────────────┘

  Result                                                             ← heading 22
 ╭ evidence panel: white, radius-panel, plate seam ────────────────────────────────╮
 │                                          │                                     │
 │  67.0                ■ High risk         │  Why                                │
 │  (score 56)          Flagged for review  │  This purchase is far from where    │
 │                                          │  Customer 009 usually shops and     │
 │  0          threshold│30            100  │  happens at an hour they have never │
 │  ███████████████▌████│██████▌███▌       │  bought anything...      (≤ 66ch)   │
 │  Geographic anomaly 35.0                 │                                     │
 │           Unusual hour 18.0              │  Recommended action                 │
 │                     Gift cards 8.0       │  Hold for review and contact the    │
 │                    Compound bonus 6.0    │  customer before releasing.         │
 │                                          │                                     │
 │  ── left 5/12 ───────────────────────────┼── right 7/12 ──────────────────────│
 ├─────────────────────────────────────────────────────────────────────────────────┤
 │  Triggered indicators                                         Points           │
 │  1  Geographic anomaly    4,210 km from usual area    ██████████████  35.0      │
 │  2  Unusual hour          Never active 00:00–05:00    ███████         18.0      │
 │  3  Gift cards            First gift card purchase    ███              8.0      │
 │     Compound bonus        3 indicators, × 1.1         ██               6.0      │
 │  ▸ Indicators that did not trigger (9)                                          │
 ╰─────────────────────────────────────────────────────────────────────────────────╯
```

Capped variant of the bar (uncorroborated cap):

```
  0         threshold│30      cap┆45              100
  ███████████████████│████████████┆░░░░░░░░         │
                                   └ overflow, 25% opacity
  Capped at 45.0 from 67.3
```

### Analyze: mobile, 375px

```
┌─────────────────────────────────────┐
│ FinShield                 [ Menu ]  │
├─────────────────────────────────────┤
│ Analyze a transaction               │
│ Score a purchase against            │
│ Customer 009's usual behaviour.     │
│                                     │
│ Try an example                      │
│ [ Card testing                    ] │  full-width, 44px, stacked
│ [ Gift cards at 2am               ] │
│ [ Ordinary groceries              ] │
│                                     │
│ ┌ form, one column ───────────────┐ │
│ │ Merchant    [_________________] │ │
│ │ Amount      [_________________] │ │
│ │ ...                             │ │
│ │ [ Analyze transaction         ] │ │
│ └─────────────────────────────────┘ │
│                                     │
│ Result                              │
│ ╭ evidence panel ─────────────────╮ │
│ │ 67.0   ■ High risk              │ │
│ │        Flagged for review       │ │
│ │ ██████████▌████│██▌█▌           │ │
│ │ Geographic anomaly 35.0         │ │  labels stack, one per row
│ │ Unusual hour 18.0               │ │
│ │ Gift cards 8.0                  │ │
│ │ Compound bonus 6.0              │ │
│ │ ─────────────────────────────── │ │
│ │ Why                             │ │
│ │ This purchase is far from...    │ │
│ │ Recommended action              │ │
│ │ Hold for review and...          │ │
│ │ ─────────────────────────────── │ │
│ │ Triggered indicators            │ │
│ │ 1 Geographic anomaly       35.0 │ │
│ │   ███████████████               │ │
│ │   4,210 km from usual area      │ │
│ │ 2 Unusual hour             18.0 │ │
│ │   ...                           │ │
│ ╰─────────────────────────────────╯ │
└─────────────────────────────────────┘
```

### Screen a message

```
  Screen a message                                                    ← title
  Paste an email or text to see which warning signs it shares with scam messages.

  Try an example  [ Account suspension notice ] [ Prize claim ] [ Delivery update ]

 ┌ white, radius-surface ─────────────────────────────────────────────────────────┐
 │ Message                                                                        │
 │ ┌────────────────────────────────────────────────────────────────────────────┐ │
 │ │ Your account has been suspended. Verify within 24 hours at ...            │ │
 │ │                                                                            │ │
 │ └────────────────────────────────────────────────────────────────────────────┘ │
 │ 182 of 5,000 characters                                    [ Screen message ]  │
 └────────────────────────────────────────────────────────────────────────────────┘

  Result
 ╭ evidence panel (same component as Analyze) ────────────────────────────────────╮
 │ 72.0  ■ High risk          │ Why                                              │
 │ ████████▌██████▌████▌      │ The message matches the pattern of an account-   │
 │ Urgency 30.0 ...           │ suspension notice: ...                           │
 │                            │ Recommended action                               │
 │                            │ Do not follow the link. Contact the company...   │
 ├────────────────────────────────────────────────────────────────────────────────┤
 │ Triggered indicators   (ranked list, matched phrase quoted as plain text)      │
 ╰────────────────────────────────────────────────────────────────────────────────╯
```

### Transaction detail (audit, review, confirmation)

```
  ‹ Transactions        ← a text link back, not an appended arrow

  Apple Store, $1,299.00                                              ← title
 ┌ facts: white, radius-surface, definition list in 3 columns (1 at 375px) ───────┐
 │ Customer        Merchant       Amount       Date and time      City           │
 │ Customer 009    Apple Store    $1,299.00    22 Dec 2026 01:53  Seattle        │
 │ Category        Transaction                                                    │
 │ Electronics     Transaction 4812                                               │
 └────────────────────────────────────────────────────────────────────────────────┘

 ╭ evidence panel (same as Analyze) ──────────────────────────────────────────────╮
 ╰────────────────────────────────────────────────────────────────────────────────╯

  Customer confirmation                                               ← heading
  Sent 22 Dec 2026 02:00. The customer answered "No, this was not me".
  The case was escalated.

  Analyst review                                                      ← heading
 ┌ white, radius-surface ─────────────────────────────────────────────────────────┐
 │ Was this assessment right?                                                     │
 │ ( ) Confirmed risk    ( ) False positive        Note [____________________]   │
 │                                                             [ Save review ]   │
 │ Saved. Reviews never change the score.        ← inline status, no toast       │
 └────────────────────────────────────────────────────────────────────────────────┘

  ▸ Audit trail                     ← disclosure, collapsed by default, 180ms
    Scored with rules "December tuning" (version a41c…) on 22 Dec 2026 01:53.
    The current rules would give the same score.
```

### Dashboard

```
  Dashboard                                                           ← title
  The last 90 days for all customers.

  ┌ summary: white, radius-surface; a definition list, not KPI tiles ──────────────┐
  │ Transactions  12,480     Flagged for review  311     Share flagged  2.5%      │
  │ Total spend   $1.92M     Customers  40                                        │
  └────────────────────────────────────────────────────────────────────────────────┘

  Risk distribution                                                   ← heading
  ┌ white ─────────────────────────────────────────────────────────────────────────┐
  │ ████████████████████████████████████████████████████▌██▌█▌                    │ one stacked bar,
  │ ■ Low 11,902   ■ Medium 267   ■ High 248   ■ Critical 63                      │ the build-up's sibling
  └────────────────────────────────────────────────────────────────────────────────┘

  Indicators triggered                                                ← heading
  ┌ white: ranked list with point bars, same component as the evidence list ───────┐
  │ 1  Unusual amount      ███████████████████   214                                │
  │ 2  Geographic anomaly  ████████████          131                                │
  │ ...                                                                             │
  └────────────────────────────────────────────────────────────────────────────────┘

  Spend by category                                                   ← heading
  ┌ table: hairline rows, numbers right-aligned, scrolls inside at 375px ──────────┐
  │ Category          Transactions        Total spend                               │
  │ Groceries                3,104         $214,880.12                              │
  └────────────────────────────────────────────────────────────────────────────────┘
```

## Component map: what each becomes

| Current                       | Becomes                                                                                   |
| ----------------------------- | ----------------------------------------------------------------------------------------- |
| `AppShell` (220px left rail)  | Top bar with wordmark, six links, customer picker; a "Menu" disclosure at ≤ 720px          |
| `Band`                        | `Section`: a heading plus content on fog, separated by space; no hairline box               |
| `ScoreBar` + `BarLabels`      | `ScoreBuildUp`: true-width segments, threshold tick, cap line and overflow, 600ms fill      |
| `Assessment` `ScoreHeadline`  | Part of `EvidencePanel` left column: numeral, level with swatch, "Flagged for review"       |
| `Assessment` `AssessmentColumns` | `EvidencePanel`: left build-up, right explanation and action, indicators below           |
| `Assessment` `ExplanationPanel` | Right column of `EvidencePanel` ("Why", "Recommended action"), capped at 66ch             |
| `AnalysisResult`              | Thin wrapper that renders `EvidencePanel` for Analyze and Screen                            |
| `IndicatorChart` (Recharts)   | `RankedList` with point bars; also used for "Triggered indicators". Recharts can be dropped |
| `Dashboard` `Stat` tiles      | `FactList`: a definition list on one surface                                                |
| `Dashboard` `RiskDistribution`| One stacked bar plus a labelled legend row, using the risk fills                            |
| `DataTable.css`, `SpendTable` | `Table`: hairline rows, right-aligned numbers, own horizontal scroll, sticky first column   |
| `CaseStrip`                   | Compact `RankedList` rows: merchant, amount, level with swatch, each a 44px link            |
| `CaseList`                    | Table of cases (customer, transactions, highest level, status) in `Table`                   |
| `CaseDetail`                  | Facts surface, timeline of flagged transactions, cited summary at 66ch, status buttons      |
| `AccountGraph`                | Unchanged shape; recolored to ink, graphite and ledger; risk color only on the risky node   |
| `CustomerInbox`               | Message list on a white surface; answer buttons 44px; inline status                         |
| `FollowUpList`                | `Table` of expired confirmations with a "Review" link per row                               |
| `ReviewPanel`                 | Surface with radio group, note field, "Save review", inline saved/error status              |
| `ReviewStats`                 | `FactList` plus a `RankedList` of false positives by indicator                              |
| `ErrorNotice`                 | Inline notice on white with a 3px ledger left border: what happened, what to do, "Try again"|
| `WakingNotice`                | Cold-start notice at 3s with automatic retry and backoff (see Copy)                         |
| `Skeleton`                    | Unchanged idea: static fog-on-white blocks in the shape of what is coming                   |
| `Placeholder`, `NotFound`     | One sentence and a link home                                                                |
| `Home`                        | Short intro, "Start here" (three paths), a live demonstration, evaluation summary           |
| `Analyze`, `Screen`           | Form on a surface, examples as secondary buttons, `EvidencePanel` result                    |
| `TransactionDetail`           | As wireframed: facts, evidence panel, confirmation, review, audit disclosure                |
| `Transactions`                | Filter row plus `Table` (merchant, amount, score and level first, so they stay in view while it scrolls), then Cases, follow-ups and review stats |
| `Ask`, `AskPanel`             | Question field and answers at 66ch; each tool lookup shown as a labelled step, not a chat bubble |
| `styles/controls.css`         | Buttons (primary, secondary, text), inputs, selects, radio, disclosure: 44px, radius-control |
| `styles/tokens.css`           | Rewritten from the token blocks in this document                                            |
| `EvaluationSummary` (new)     | "How well it works" on Home (no new route): figures imported at build time from `backend/evaluation/baseline.json` and the offline red-team summaries, one plain line each |
| `RankedList`, `Disclosure` (new) | The ranked list with point bars, and the 180ms expanding section                      |

## Review: what still looks like a default template, and the fix

| Risk of looking templated                          | Fix                                                                                  |
| -------------------------------------------------- | ------------------------------------------------------------------------------------ |
| A row of KPI tiles on the dashboard                | One `FactList` on a single surface; the numbers read as a ledger, not tiles         |
| A Recharts bar chart with default axes and tooltip | `RankedList` with point bars, direct labels and no hover-only data                  |
| A left nav rail with a logo on top                 | A slim top bar; the content column is the whole page                                 |
| A homepage hero with a big headline and two buttons| A plain one-line statement, then "Start here" as three described paths              |
| Rounded pill badges for risk level                 | Level written out next to a 10px square swatch; no filled pills                      |
| Example prompts as pill chips                      | Secondary buttons with radius-control, labelled with what they load                 |
| One identical card per indicator                   | A ranked list with point bars, inside the evidence panel                             |
| The same shadow on every surface                   | No shadows: plates have a hairline edge and an inset seam                           |
| One radius everywhere                              | 14 / 8 / 6 / 2 by hierarchy                                                          |
| Toasts for "saved"                                 | Inline status next to the button that caused it                                      |
| Spinners while loading                             | Static skeletons in the shape of the content                                         |
| Teal "low" reading as a green "safe" light         | The label is always "Low risk", and the teal fill appears only in the bar and swatch |
| Zebra-striped tables with heavy headers            | Hairline rows, a graphite header row in `--text-small` at 500, no stripes           |
| Empty states with an illustration                  | One sentence saying why it is empty and what to do                                   |

## Mission control

FinShield reads as an instrument panel from the 1960s and 70s space programme, applied to
money: navy instrument bands, plates with seams, scales with tick marks, orbits. It is space
age, not cyberpunk, and it stays as readable as the plain version.

**Forbidden.** Neon or glow, glassmorphism, gradients, matrix rain, hex grids, terminal green,
scanlines, radar sweeps, typing-terminal effects, dark backgrounds behind body text in the
default theme, monospace labels, all-caps eyebrow labels, and hover animations on every card.
**Every new visual encodes data.** Nothing is purely decorative.

### Tokens and contrast

| Token | Value | Use | Contrast |
|---|---|---|---|
| `--navy` | #0B1F33 | The header band and the orbit panel only | n/a |
| `--navy-text` | #F2F4F6 | Primary text on navy, and the focus ring there | 15.1:1 |
| `--navy-secondary` | #8FB3D1 | Secondary text on navy, and the rings that carry data | 7.6:1 |
| `--navy-grid` | #1E3A55 | Unlabelled reference lines (hour spokes) and panel edges only | 1.4:1 |
| `--signal` | #3FA7C9 | Live AI activity only: the visor while thinking, a running step | 6.0:1 on navy and on the visor |
| `--signal-on-light` | #2E8FB0 | The same, on white or fog | 3.7:1 white, 3.3:1 fog |
| `--risk-critical-on-navy` | #E07A9A | Critical points on the orbit (the light value is 2.2:1 there) | 5.9:1 |
| `--normal-on-navy` | #9AA7B1 | Orbit points with nothing unusual | 6.8:1 |

Signal cyan is never text. Ledger blue is 1.9:1 on navy, so links on navy use `--navy-text`.
Low, medium and high keep their light values on navy (3.5, 5.0 and 3.6:1).

### Orbit view (the signature)

`components/OrbitView.jsx`, with the mapping in `components/orbit.js`. It appears on Home (the
top transaction's customer), each transaction page and each case page (that customer, with
the item outlined).

- **The dashed ring** is the customer's usual behaviour: a transaction with nothing unusual
  (risk score 0) sits on it. The usual active hours are a thicker arc on the ring.
- **Distance outward from the ring is the engine's risk score**, linearly, from the ring
  (score 0, radius 78) to the outer edge (score 100, radius 172). The score is the documented
  anomaly measure: deterministic, exact and already computed. The API exposes no per-transaction
  z-score and no standard deviation for lists, and a z-score worked out in the browser would be
  a new, unexact number, so none is used. A solid ring marks the review threshold (30): points
  past it are flagged.
- **Angle is the time of day**, clockwise from 00:00 at the top, read from the timestamp's text.
- **Points:** grey and small at score 0; larger and in the risk colour above 0; ringed when focal.
- **Data:** the customer's 100 most recent transactions, from `GET /transactions`.
- **Interaction:** points above 0 are keyboard stops (most unusual last in drawing order,
  named "Transaction 003360, $500.00, score 100.0, Critical risk"). Hover or focus shows a
  readout with the id, amount and score; click or Enter opens the transaction. Points at 0
  are hover-only, so the panel is not 100 tab stops. Beside the chart, "Furthest from usual"
  lists the top five as 44px links: the way in by touch and for screen readers.
- **Motion:** each point settles outward from the ring to its radius once, over 700ms. Then
  nothing moves. Under reduced motion, points are drawn in place.

**Worked example: txn_003360.** Customer 017 averages $116.49 and is usually active 08:00 to
23:59. The transaction is $500.00 at 15:16, score 100.0, critical. Angle = 15.27 h ÷ 24 ×
360° = 229°, inside the active arc; radius = 78 + 94 × 100 / 100 = 172, the outer edge, past
the threshold ring (radius 106.2). Of the customer's 100 most recent transactions, 85 score 0
and sit on the ring, 15 sit off it, and 3 are past the threshold ring.

### Telemetry details

- **Score build-up:** minor ticks every 5 points and major every 10 under the track, 0 and
  100 labelled at the ends, the threshold marker, segments largest first, capped overflow
  faint past the cap.
- **Lock-on:** segments fill in sequence, each over its share of 600ms, and the numeral
  settles into place (opacity and a 6px rise) as the last one locks on. It never counts up.
  With the orbit's settle, these are the only load motions in the app.
- **Plate seams:** see "Space, shape and depth". Radius by hierarchy: panels 6px, surfaces 4px,
  controls and chips 3px.
- **Account graph as a star chart:** accounts are points, payments thin lines from sender to
  payee, the customer under investigation a ringed ledger-blue star. Names and figures sit
  beside their point so no line crosses a label.
- **Avatar:** the visor is a dark plate everywhere, so its colours are set for the visor:
  lit segments `--navy-secondary`, thinking `--signal`.

### Night watch

An opt-in dark theme: the "Night watch" toggle in the header sets `data-theme="night"` on
`<html>` and remembers the choice in this browser. The default is light, and the theme never
switches on by itself. Every pair passes AA on the page (#0B1F33), a surface (#112A42) and a
tint (#1B3B5A):

| Role | Value | Page / surface / tint |
|---|---|---|
| Text | #F2F4F6 | 15.1 / 13.3 / 10.5 |
| Secondary text | #A9C3DA | 9.2 / 8.0 / 6.3 |
| Control borders | #6F8FAD | 4.9 / 4.3 / 3.4 |
| Links, primary | #8CC0EA | 8.6 / 7.6 / 6.0 |
| Risk fills (low, medium, high, critical) | #3FA39A, #C9962E, #E0744A, #E07A9A | all at least 3.7 |
| Risk text | #7FD0C7, #E8BD62, #F29B78, #F2A3BA | all at least 5.4 |

## Analyst chat (Ask)

The FinShield analyst explains and investigates; it never decides. The page
(`pages/AskChat.jsx`) is a thread, not a dashboard.

- **Avatar.** `public/avatar.svg`, inlined by `components/Avatar.jsx` (parsed and imported as
  a node, never `innerHTML`). Its colors map to tokens through `--fs-ink`, `--fs-ledger` and
  `--fs-graphite`. `data-state` on the svg root: `idle`, `thinking` (tools running),
  `answering` (text arriving) and `unavailable` (no key, budget spent, or an error). The visor
  animation belongs to the SVG and stops under reduced motion. Its state rules live in
  `Avatar.css`, not in a `<style>` in the SVG: the CSP allows no inline styles, and even parsing
  one with `DOMParser` logs a violation. Sizes: 48px in the header (named, with
  its title), 32px beside each answer (decorative, `aria-hidden`).
- **Voices.** Questions sit right-aligned on `--ledger-tint`. Answers sit on white surfaces with
  the avatar beside them. Both are capped at `--measure`.
- **Answers are segments.** Text, and references that become links: transactions to
  `/txn/:id`, cases to `/transactions?case=…`. Customers stay text, because they have no page.
  An id is never shown raw.
- **Step trail.** A `Disclosure`, collapsed by default: "How I found this (3 steps)". While
  tools run, one live status line shows the current step ("Checked the history of Customer
  009…").
- **Rules-engine answers.** When the model is unavailable, starters are answered from the same
  tools by templates, under a plain label: "From the rules engine, not the AI". Other questions
  get only the reason, never a stand-in answer.
- **Follow-ups.** Two or three `.chip` buttons (secondary, `--radius-control`, 44px), worded
  by fixed templates, not by the model.

## Rendering untrusted text

The explanation is model output, and merchant names, cities and indicator details come from
data. Render all of it as text: no `innerHTML`, no `dangerouslySetInnerHTML`, no Markdown
rendering. Never build a URL, CSS value or class name from API text. Read the API base URL from
build-time configuration only.
