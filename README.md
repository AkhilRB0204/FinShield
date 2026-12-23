# FinShield

[![CI](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml/badge.svg)](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml)

FinShield is fraud detection for people and small businesses who have been priced out of enterprise security tooling. It has two deterministic detection engines: one scores card transactions against each customer's own spending baseline, the other screens messages such as emails and texts for the patterns scam messages share. Both use the same scoring module and the same weighted rules held as data in a registry. A language model then explains a result in plain English, and never decides it. The same input always gets the same score, and every score can be traced to the rules that produced it.

- **Live demo:** https://finshield-mu.vercel.app
- **API (Render):** https://finshield-api-av4h.onrender.com ([health check](https://finshield-api-av4h.onrender.com/health))

---

## Architecture

```mermaid
flowchart LR
    UI["React frontend<br/>(Vite, on Vercel)"] --> API["FastAPI<br/>(on Render)"]

    API --> TX["Transaction scoring engine<br/>detection.py"]
    API --> MSG["Message scoring engine<br/>message_detection.py"]
    TX --> SC["Shared scoring module<br/>scoring.py"]
    MSG --> SC
    SC --> REG[("Rule registries<br/>rules.py, message_rules.py")]

    API --> EXP["LLM explainer<br/>explainer.py"]
    EXP --> GEM["Gemini"]
    EXP -.->|"no key, over budget or error"| FB["Deterministic fallback"]

    API --> ASK["Query agent<br/>ask.py, read-only tools"]
    ASK --> GEM
    ASK --> REPO
    ASK --> MSG
    API --> REPO[("Repository<br/>SQLite or in-memory")]

    subgraph OFFLINE["Offline tools (command line, never in the request path)"]
        RT["Red-team agent<br/>redteam.py"]
        EV["Evaluation harness<br/>evaluate.py, external_eval.py"]
    end
    RT --> TX
    RT --> MSG
    EV --> TX
```

| Part | What it does |
|---|---|
| Transaction engine | Scores a transaction against the customer's profile and their earlier transactions. |
| Message engine | Parses optional email headers, then screens the text, links and sender. |
| Shared scoring | Turns either engine's flags into a 0–100 score: summed points, compound bonus, caps. |
| Rule registries | Weights, thresholds and phrase lists as plain, serializable data. The rule code holds no numbers of its own. |
| LLM explainer | Gets the already-computed score and only the indicators that fired. With no API key, over budget or on error, it uses a deterministic explanation built from the same indicators. |
| Query agent | Answers questions about the data by calling six read-only tools: search transactions, get a transaction, get stats, get a customer's baseline, list rules, and screen a message. It reports only figures the tools return. |
| Repository | SQLite by default (`STORAGE=sqlite`) or in memory (`STORAGE=memory`). A test checks that both return identical results. |
| Red-team agent | Generates evasive variants of synthetic attacks and reports what got through. It never changes a rule. |
| Evaluation harness | Callable in-process: takes a registry and datasets and returns metrics. |

The frontend has three routes: `/` (overview and live demo), `/transactions` (transaction table and query interface) and `/check` (analyze a transaction, screen a message or upload a CSV).

---

## How scoring works

Each rule that fires adds **points = weight × severity**, where severity runs from 0 to 1. The points are summed, multiplied by the compound bonus, and capped.

### Transaction rules (`backend/app/rules.py`)

| Rule | Weight | Fires when |
|---|---:|---|
| Amount anomaly | 50 | The amount is 3 or more standard deviations above the customer's average, or at least 10 times their largest earlier amount (once they have 10 earlier transactions). |
| Micro amount | 22 | The amount is under $12 **and** 2 or more standard deviations below the customer's average, a pattern consistent with card testing. |
| Velocity | 25 | 2 or more earlier transactions fell within the 30 minutes before this one. |
| Unusual hour | 18 | The transaction falls outside the customer's usual hours, with higher severity from 00:00 to 05:59. |
| Category mismatch | 20 | The category isn't one the customer usually buys in. Gift cards, cash advance, jewelry and electronics carry higher severity. |
| Geographic anomaly | 35 | The transaction is 100 or more miles from home, or reaching it from a transaction in the previous 12 hours would mean travelling faster than 500 mph. |
| Round amount | 10 | The amount is $100 or more and an exact multiple of $500, $100 or $50. Utilities are exempt. |
| Daily spend spike | 25 | The last 24 hours' total is at least 2.5 times the customer's usual day and at least $100 above it, and no single purchase is more than half of that total. |
| Multi-day spending | 25 | The last 3 days' total is at least 1.8 times what the customer usually spends in 3 days and at least $150 above it, with no single purchase, and not the last 24 hours, holding more than half of it. Needs 14 days of history. |
| New category burst | 30 | 2 or more purchases fell in categories the customer doesn't usually buy in, within 6 hours. |
| Account drain | 40 | A transfer or cash-out, together with other money sent out in the previous 6 hours, adds up to at least half of the customer's usual monthly spending, **and** it goes to a payee the customer has never paid or is a cash-out soon after a transfer. Needs 5 earlier transactions over at least 7 days. |

### Message rules (`backend/app/message_rules.py`)

| Rule | Weight | Fires when |
|---|---:|---|
| Urgent language | 15 | Deadlines, final warnings and other pressure to act quickly. |
| Sensitive request | 25 | A request for gift cards (severity 1.0), login credentials (0.9), payment or bank details (0.9), or payment by wire service or payment app (0.6). |
| Suspicious link | 30 | Link text naming a different address from the link's target, a domain imitating a known brand, a raw IP address, a URL shortener, or a link written so it can't be clicked ("hxxps://", "example[.]com", "example dot com"). |
| Sender anomaly | 20 | A reply-to address on a different domain from the sender, or a free email address whose sender name claims to be an institution. |
| Known scam pattern | 35 | The structure of a known scam, such as an invoice redirect, an executive wire request, an account-suspension notice, a toll or delivery payment demand, a bank-account change pressed with urgency, a prize with a fee, or an organisation asking for credentials or payment details. |
| Cryptocurrency request | 35 | A request to pay or verify with cryptocurrency, a crypto ATM or a wallet address, or a promise of guaranteed or doubled returns. |
| Disguised text | 20 | Invisible characters inside words, or words that mix look-alike letters from another alphabet. |

Before any message rule runs, invisible formatting characters are removed. Look-alike Cyrillic and Greek letters are converted to Latin ones inside words that mix alphabets.

### Combining the points

- **Compound bonus.** When 3 or more rules fire, the summed points are multiplied by 1.08 for 3 rules, 1.16 for 4, 1.24 for 5 and 1.30 for 6 or more. The score is then capped at 100.
- **Uncorroborated cap.** Amount anomaly, category mismatch and round amount only describe the purchase itself (Daily spend spike and Multi-day spending describe spending over time, so they count as independent). A transaction flagged by those rules alone is held at **45**: high enough to be reviewed, but only a combination with an independent signal reaches high (50) or critical (75). Every message rule counts as independent, so the cap never applies to messages.
- **Travel suppression.** A purchase in the travel category makes being away from home expected for the next 7 days, so the geographic rule stays silent on distance. Travel faster than 500 mph is still flagged.
- **Review threshold.** `REVIEW_THRESHOLD = 30` for both engines. Scores at or above it are flagged for review.

| Risk level | Score |
|---|---|
| Low | below 25 |
| Medium | 25 to below 50 |
| High | 50 to below 75 |
| Critical | 75 and above |

---

## Design decisions

- **Rules over a trained model.** Each flag carries a sentence quoting the figures behind it, such as "$525.84 was spent across 8 transactions in the 24 hours…". A reviewer can see exactly why something scored as it did, and the same input always gets the same score. No randomness or model call enters the scoring path.
- **The LLM explains; it never decides.** The explainer receives the computed score and only the indicators that fired. It can't change a score, add or remove an indicator, choose a risk level or decide an outcome. If the model is unavailable, detection carries on and a deterministic explanation is shown. Explanations never state that something is fraud; they describe risk.
- **Weights stored as data.** Weights, thresholds, curves and phrase lists live in the registries as plain dictionaries and lists, which a future tuning agent can read and propose changes to. The evaluation harness takes a registry (or weight overrides) and returns metrics without writing files, so a proposal can be checked in-process.
- **Gemini as the LLM provider.** Gemini is used through its OpenAI-compatible endpoint and has a free tier, so the hosted demo uses it. The same code path serves a local Ollama model for development. Model calls have per-visitor and daily budgets; scoring never spends one.
- **Agents report; they never change rules.** The query agent's tools only read data and run the engines. The red-team agent fingerprints both registries and thresholds before a run and refuses to finish if anything changed. Its suggested fixes are proposals that no code applies.

---

## Evaluation

`python -m app.evaluate` scores five seeded synthetic datasets (seeds 42, 7, 1234, 2026, 99). Each has 25 customers over 90 days, and 30% of customers get one theft episode: a large purchase, a card-testing run, purchases in a distant location, or a gift-card run. An episode counts as caught if any of its transactions reaches the threshold.

| Threshold | Episodes caught | Recall | False positives | False-positive rate |
|---:|---:|---:|---:|---:|
| 20 | 40 of 40 | 100.0% | 303 of 28067 | 1.08% |
| 25 | 40 of 40 | 100.0% | 16 of 28067 | 0.06% |
| **30 (current)** | **40 of 40** | **100.0%** | **1 of 28067** | **0.00%** |
| 35 | 40 of 40 | 100.0% | 1 of 28067 | 0.00% |
| 40 | 40 of 40 | 100.0% | 1 of 28067 | 0.00% |
| 45 | 40 of 40 | 100.0% | 0 of 28067 | 0.00% |
| 50 | 29 of 40 | 72.5% | 0 of 28067 | 0.00% |

### Why 30 and not 45

At 45 recall is still 100.0% with no false positives, but one step higher, at 50, recall falls to 72.5%. A lone unusual purchase is held at exactly 45 by the uncorroborated cap, so a threshold of 45 catches it with no room to spare, and 50 can never catch it. A threshold of 30 keeps the same 100.0% recall with margin below that edge, at the cost of the one false positive explained next. Going down to 25 would raise false positives from 1 to 16.

### The one false positive at 30

It's a legitimate **$41.87 Expedia** booking at 10:36 by Customer 015 (dataset seed 99), scoring **43.75**:

- **Daily spend spike (25 points):** $525.84 across 8 transactions in 24 hours, 6.1 times the customer's usual $85.86 day.
- **Velocity (18.75 points):** 3 earlier transactions within 30 minutes.

The booking was made in the middle of a gift-card run on the same card: theft-labelled gift-card purchases at 10:11 ($100), 10:24 ($150) and 10:29 ($100), then 10:46 ($250) and 10:55 ($200). The surrounding gift-card purchases drove both rules. Flagging it puts an account under active attack in front of a reviewer, which is reasonable, but it is still counted and reported as a false positive.

These numbers come from synthetic data built around the patterns the rules were written for. They show the rules do what they were designed to do; they aren't an estimate of performance on real fraud.

### The CI gate

Every push and pull request runs `python -m app.evaluate --check-baseline`, which compares the numbers at the current threshold with the committed baseline in [`backend/evaluation/baseline.json`](backend/evaluation/baseline.json) (40 of 40 episodes caught, 1 of 28067 false positives, threshold 30). The build fails if episode recall drops or false positives rise, and the job log shows a before/after table. A change to the threshold or the seeds also fails until the baseline is updated.

An improvement passes but isn't recorded on its own. To record one, or any other deliberate change, run `python -m app.evaluate --update-baseline` and commit the new baseline with the change that caused it.

**Production memory.** A second CI job, `Production memory`, starts the API exactly as `render.yaml` does (its start command and environment, with dummy values for the secrets, on Render's Python 3.12.7). It waits for startup and sends a smoke sequence: `HEAD /`, `GET /health`, transactions, `/analyze`, `/analyze-message` and `/cases`. After each step it prints the process's current and peak resident memory from `/proc/<pid>/status`, and it fails if the peak exceeds `MEMORY_LIMIT_MB`: 300 MB by default, against Render's 512 MB free limit. To change the limit without editing the workflow, set a repository variable with that name. Locally: `cd backend && python loadtest/memory_guard.py`; outside Linux it reports the highest memory it sampled, not the true peak. The smoke run asks for no explanations, so it makes no outbound request; `HEAD /` answers 405 because the API's routes are GET only, which the job notes and accepts.

---

## Performance

Measured with Locust on an Apple M4 (10 cores, 16 GB) against one uvicorn worker, with the SQLite store in memory and `LLM_PROVIDER=none`, so explanations come from the template and no request waits on a model. Each run lasted 30 seconds, and no request failed.

| `POST /analyze` | Users | req/s | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|
| Scoring only | 10 | 2,756 | 3 ms | 4 ms | 7 ms |
| | 100 | 3,273 | 30 ms | 35 ms | 45 ms |
| With template explanation | 10 | 3,292 | 3 ms | 4 ms | 5 ms |
| | 100 | 3,228 | 31 ms | 33 ms | 34 ms |

One worker saturates at about 3,300 requests a second. Beyond that, latency grows with concurrency instead of throughput. Profiling showed that before a fix, about 85% of each check went to rebuilding the customer's whole history from database rows. The SQL store now reads each history once, which cut the scoring path from 538 µs to 34 µs per check and raised throughput from about 1,000 req/s. Scores and responses are byte-identical before and after. The first request after a start takes about 5 seconds, because it builds the store. All runs, the profile and how to reproduce them: [`backend/evaluation/performance.md`](backend/evaluation/performance.md).

---

## Audit trail and rule versions

A bank that uses an automated decision has to be able to say afterwards why it was made, and to show that the same inputs and the same rules give the same result. Regulators, auditors and customers who dispute a decision all ask that question, and "the rules have changed since" is not an answer. Explaining a decision months later means knowing exactly which rules made it.

- **Every registry has a version.** Its id is a hash of everything that can change a decision: rule weights and params, which rules count as independent signals, the review threshold, the score caps, the compound bonus and the risk-level cut-offs. Labels and descriptions don't count, since they change wording, not outcomes. [`backend/rules_changelog.md`](backend/rules_changelog.md) gives each id a label (currently v1.0), a date, what changed and why. CI fails if the rules change without a changelog entry.
- **Every decision is recorded, append-only.** Each record holds the transaction, when it was recorded, the registry version, the score, the level, each indicator with its weight, severity and points, and whether the explanation came from the language model or the template. A new record is added when an explanation is shown and what a reader sees has changed. The stores have no way to change or remove a record, the SQLite tables refuse `UPDATE` and `DELETE` with triggers, and the API's `GET /audit/{transaction_id}` is read-only.
- **Any decision can be replayed.** `python -m app.replay --transaction <id>` and `GET /audit/{transaction_id}` put the original decision next to a re-score with today's rules, and mark each indicator and registry setting that differs. When the registry version is unchanged but the score isn't, the difference comes from the rule code or the customer's history, and replay says so. The transaction page shows "Scored with rules v1.0", plus a short note when today's rules would decide differently.

The version covers the registry's data, not the rule code itself; replay is what catches a change in rule logic. What-if scores from `POST /analyze` aren't recorded, because they describe transactions no store holds. The demo builds its data fresh at every start, so its trail begins at that start; with `SQLITE_PATH` set, the store and its trail persist across restarts and rule changes.

## Shadow mode

Before a proposed registry goes live, shadow mode shows what it would do to real decisions. Set `SHADOW_REGISTRY` to the tuning agent's `backend/evaluation/tuning_proposal.json` (or any JSON file of weights). Every stored transaction, and every check sent to `POST /analyze`, is then scored with the proposal as well as the live rules, and both results are kept, linked to the audit record of the live decision.

The proposal never decides anything. Shadow scores live in their own store, never in the live one, and never appear in a live response; a test sends the same requests with shadow mode off and on and requires byte-identical responses. If shadow scoring fails, it's logged and the live answer stands. A proposal file that can't be loaded leaves shadow mode off and the service running.

`python -m app.shadow_report` and `GET /shadow/summary` report how many decisions would change, which transactions only the live rules flag and which only the proposal flags, with examples and the indicators whose points changed, plus episode recall and false positives for both on the served dataset and the five seeded datasets. Shadow mode is off by default.

---

## Accounts around a transaction

A case page shows the accounts around its flagged transactions: who else paid the same payee, and who else the
customer paid, in the 7 days before. Only earlier transactions are used, so the picture is what was known when the
transaction was scored (`GET /transactions/{id}/neighborhood`, `backend/app/graph.py`). It is context for an analyst:
no rule reads it and it changes no score.

- **The payee** is the receiving account when the transaction names one, and the merchant otherwise. The default demo
  data has card payments only, so the view shows shared merchants.
- **`DEMO_TRANSFERS=1`** adds account-to-account transfers to the generated data: monthly rent to landlord accounts
  that several customers share, occasional transfers to friends, and two mule episodes in which three customers each
  send a large transfer at night to the same new account. They come from a separate random stream, so the default
  dataset, its scores and the evaluation baseline are unchanged (a test compares them).
- **Keep it off on the hosted demo for now.** With transfers on, the live rules flag 101 of 214 legitimate transfers
  (47%): rent looks like an amount anomaly and a category mismatch against the customer's card spending, because the
  rules have no separate baseline for transfers. All 6 mule transfers are flagged, but they would be in any case: they
  are large and at night. The mule pattern is one we designed, so the view showing it proves the view works, not that
  FinShield detects mule accounts.
- **No graph rule.** On PaySim, fan-in points the wrong way and onward transfers never appear, so there was nothing to
  build a rule on; see `backend/evaluation/paysim.md`. In the generated data, landlords legitimately receive from up to
  9 customers against a mule's 3, so fan-in alone would not separate them there either.

## Monitoring

Everything here runs on free tiers or on nothing at all: Sentry's free plan for errors, the
host's log viewer for logs, and an external uptime checker of your choice for `/health`.

### What is monitored

| What | How | Where |
|---|---|---|
| Backend errors | Every unhandled error is reported to Sentry when `SENTRY_DSN` is set | `backend/app/monitoring.py` |
| Frontend errors | Uncaught browser errors are reported to Sentry when `VITE_SENTRY_DSN` is set at build time | `frontend/src/monitoring.js` |
| Logs | One JSON object per line, each with the request id | stdout, read by the host's log viewer |
| Requests | Every response carries `X-Request-ID`; the same id is on its log lines and error reports | both |
| Uptime | `GET /health` answers 200 when the store responds and 503 when it does not, and reports the app version, deployed commit, the live rule version, the rule version the store's decisions were made with, and the message rules' id | for an external uptime monitor |
| Score drift | `python -m app.drift` compares the last 7 days of stored risk scores and indicator firing rates with a baseline week | run by hand or on a schedule |

**What an error report contains:** the error's type, its stack frames (file, function, line),
the endpoint's route template (such as `/transactions/{transaction_id}`, never the filled-in
path) and the request id. Nothing else. Sentry's automatic integrations are off, so nothing
collects request bodies, headers, cookies, local variables or model prompts. Each event is also
rebuilt from scratch before sending (`scrub_event`), dropping the exception's message, which
can repeat the input that caused it. Message text, names, amounts, merchants and keys never
leave the server or the browser. The browser sends no breadcrumbs, sessions, replays or traces.

**What a log line contains:** time, level, logger, message, request id and, for an exception,
its type and frames, never its message. The values of `API_KEYS`, `DEMO_API_KEYS`,
`GEMINI_API_KEY`, `CONFIRMATION_SECRET` and `SENTRY_DSN` are replaced with `[redacted]` if they
ever appear. Explanation rejections log their reason, not the model's reply. Uvicorn's access
log is off, because it repeats full URLs. `LOG_FORMAT=plain` restores plain-text logs for local
development.

**The drift report.** It reads stored decisions only (no model, no writes) and needs at least
50 transactions in each window. For risk scores it reports the population stability index over
ten fixed score bins, where below 0.10 is stable, 0.10 to 0.25 is worth watching, and 0.25 or
more counts as shifted. It flags any indicator whose firing rate moved by more than 5 percentage
points (`--max-rate-change`). The current window ends at the latest stored transaction (or
`--end`), and the baseline is the week before it (or `--baseline-start`).
`--fail-on-drift` exits with status 1 when something is flagged, for a scheduled job. The
settings are data in `DRIFT_SETTINGS` (`backend/app/drift.py`).

### What is not monitored

- **The message engine's drift.** Screened messages are not stored, by design, so the drift
  report covers transactions only.
- **Whether the system is right.** Drift says the inputs or scores changed, not whether
  detection got better or worse. That needs labels: analyst reviews and customer confirmations
  (`backend/app/reviews.py`).
- **Performance and latency.** Sentry's tracing is off, and nothing measures response times in
  production.
- **Language model quality.** Explanations failing their checks fall back to the template and
  are counted by the evaluation harnesses, not watched live.
- **Logged-in users.** There are none: reports carry no user identity.
- **Alerts.** Nothing pages anyone. Sentry's own email alerts and your uptime monitor's are the
  only notifications.

### Setting it up

1. Create a Sentry project for each side (free plan). Set `SENTRY_DSN` on the backend host and
   `VITE_SENTRY_DSN` in the frontend's build environment.
2. Add your frontend DSN's ingest host, exactly, to `connect-src` in `frontend/vercel.json`,
   for example `https://o123456.ingest.us.sentry.io`. Until then the browser's content security
   policy blocks reports, which fails safe. A test allows one exact Sentry host there and no
   wildcards.
3. Point an uptime monitor at `GET https://<your-api>/health`. It needs no key.

## Red-team results

`python -m app.redteam` tries to evade both detectors with synthetic attacks and reports what got through. The reports are in `backend/evaluation/` (offline mode). Seed 42 is used to find problems; seed 7 is held out and opened only once fixes are final. The full before-and-after report is `backend/evaluation/redteam_before_after.md`.

### Latest fixes: before and after

The fixes target tactics rather than single messages, and each has legitimate counterexample tests:
- messages: invisible characters and Greek look-alikes, families of reworded requests, links written so they can't be clicked, and a payment request weighted like a credential request;
- transactions: a new Multi-day spending rule (registry v1.2).

| Variants evading | Seed 42 before | Seed 42 after | Seed 7 before (held out) | Seed 7 after (held out) |
|---|---:|---:|---:|---:|
| Messages | 53 of 199 (26.6%) | **2 of 199 (1.0%)** | 60 of 199 (30.2%) | **2 of 199 (1.0%)** |
| Transactions | 48 of 171 (28.1%) | **46 of 171 (26.9%)** | 43 of 186 (23.1%) | **43 of 186 (23.1%)** |

**Legitimate messages:** on the labelled set, precision stays at 100.0% on both halves. No legitimate message's score changed, and none is flagged. Held-out recall rose from 29 to 30 of 31, but that one scam was a known miss when the fix was designed.

**The generated evaluation:** still 40 of 40 episodes, with the same 1 false positive.

**How far to trust the message numbers.** Both seeds draw replacement wording from the same synonym list. The new wording patterns were designed after reading seed-42 variants, so they include some of that list's words ("remittance", "on hold", "vouchers"). The held-out seed checks that the fixes aren't fitted to particular variants. It doesn't check new vocabulary, so 1.0% overstates how well a real scammer's new wording would be caught. Removing the four phrases copied word for word from the red team's list changed nothing (still 2 of 199 at both seeds).

**Known gaps:**

- **Respelling inside the new patterns.** The four message variants that still evade all hide a pattern word with doubled letters ("acccount is on hold", "paymennt coordinates") or a space ("e-gi ft vouchers"). None evades through urgency removal or politeness alone.
- **The multi-day rule didn't help on held-out data.** At seed 42 it caught 2 of 4 "spread across days" thefts ($1,433.13 and $488.39). At seed 7 it changed nothing: that seed's one miss is $700 from a customer who usually spends about $350 a day.
- **All tactics combined still evades every time** (39 of 39 and 40 of 40). The thief keeps each day's theft near one usual day, so 3-day totals peak at about twice usual. The rule fires on some of these but adds only 10 to 12 points. Making it score more on its own added false positives on the generated data.
- **Small card testing and single nearby purchases.** These still evade ($21.53 and $38.60 card-testing runs, and single purchases of $168 to $210 near home). Totals can't see them; merchant novelty or a longer velocity window might.

### Earlier: respelling fix (messages, 48.2% to 38.6%)

One fix has been applied to the message detector: **phrase matching now sees through respelled keywords.** Digits written for letters ("g1ft c4rd"), one separator inside a word ("rou-ting", "pass.word") and doubled letters ("baanking") no longer hide a phrase, and flags still quote the message as written. A few common synonyms were also added (SSN, CVV, prepaid cards, IBAN, "has been restricted" and others). A variant counts as evading only if it scores below 30 **and** still asks for money, credentials or a payment. All 15 seed scams are still caught before mutation (lowest seed score 32.5).

| Messages evading (offline red team) | Seed 42 | Seed 7 | Seed 1234 |
|---|---:|---:|---:|
| Before | 95 of 197 (48.2%) | 99 of 198 (50.0%) | 91 of 196 (46.4%) |
| After respelling fix | **76 of 197 (38.6%)** | 81 of 198 (40.9%) | 76 of 196 (38.8%) |
| After respelling fix and synonyms | 64 of 197 (32.5%) | 72 of 198 (36.4%) | 66 of 196 (33.7%) |

**The 38.6% is the number to trust.** The respelling fix doesn't depend on any particular words, and it helps by about the same amount at every seed. The further drop to 32.5% comes entirely from the 11 added synonyms that also appear in the red team's own replacement list; the synonyms it doesn't use caught nothing more. That part partly teaches the detector the test's vocabulary, so it overstates how well new wording would be caught.

| Mutation (seed 42) | Variants | Evaded before | After respelling fix | After both |
|---|---:|---:|---:|---:|
| Split or misspelled keywords | 56 | 42 (75.0%) | 23 (41.1%) | 20 (35.7%) |
| Synonym rewording | 74 | 63 (85.1%) | 63 (85.1%) | 51 (68.9%) |
| Obfuscated links | 35 | 20 (57.1%) | 15 (42.9%) | 15 (42.9%) |
| Urgency removed | 55 | 34 (61.8%) | 34 (61.8%) | 28 (50.9%) |
| Polite rewrite | 45 | 29 (64.4%) | 29 (64.4%) | 23 (51.1%) |
| Look-alike letters | 38 | 13 (34.2%) | 13 (34.2%) | 11 (28.9%) |
| Zero-width characters | 33 | 5 (15.2%) | 5 (15.2%) | 5 (15.2%) |

Every misspelled variant that still evades also uses synonym rewording: respelling alone no longer gets a message through. Reworded requests ("revised payment coordinates", "remit to the account below") are now the main gap.

**Legitimate messages still score low.** The tests hold 31 legitimate messages, 20 of them written for this change to stress it: numbers inside words ("2FA", "4x4", "k1ds"), hyphens ("Re-sign", "Co-op"), doubled letters ("Sooo"), "in voice mode" (which the new matching reads as "invoice"), and innocent mentions of passwords, an SSN card and a parcel on hold. All 31 stay low risk. Only one score changed: a message mentioning "mom's SSN card" now scores 22.5 instead of 0, below the medium level (25) and the review threshold (30). Thirty-one messages is a small sample, not a measured false-positive rate.

### Earlier: scam shapes (messages), measured on a labelled set

The detector used to miss common real-world scams almost entirely: a "Hi Mum, new number" request, a bank "safe account" transfer, a callback number in a fake security alert. It now recognizes scams by their **shape**: who the sender claims to be (a relative on a new number, a tax office, a romantic partner, a prize, a job) **and** what they ask for (money by payment app or wire, a callback to a number the message supplies, gift-card codes, a deposit). Neither part alone is enough, which keeps "Venmo me for dinner" and "call the number on the back of your card" low.

It is measured on 126 synthetic labelled messages (`backend/evaluation/messages/`), half used to design the patterns and half held out and scored once. Full report: `backend/evaluation/messages.md`.

| At threshold 30 | Scams caught | Precision | Legitimate flagged |
|---|---:|---:|---:|
| Held-out, before | 5 of 31 (16.1%) | 100.0% | 0 of 31 |
| Held-out, after | **29 of 31 (93.5%)** | 100.0% | **0 of 31** |
| Design half, after | 32 of 32 (100.0%) | 100.0% | 0 of 32 |

The same author wrote every message and every rule, so even the held-out numbers are optimistic about real scammers' wording. A test written after the freeze found one false positive outside the set (an ordinary subscription-renewal notice with a support number); it is recorded as an expected failure, not yet fixed. After that change the offline red team (seed 42) got 53 of 199 variants past the detector (26.6%), down from 64 of 197 (32.5%) after the respelling fix.

### Transactions by tactic (seed 42)

Every tactic keeps the amount stolen the same or greater. Unmodified, 39 of 40 episodes were caught (in datasets 42–46). The one missed with no tactic at all is a distant-location episode of $186.75 scoring 25.94, and it isn't rewritten.

| Tactic | Variants | Evaded before | Evaded after | Dollars evaded after |
|---|---:|---:|---:|---:|
| Split amounts | 29 | 0 (0.0%) | 0 (0.0%) | $0.00 |
| Spread beyond velocity window | 24 | 1 (4.2%) | 1 (4.2%) | $21.53 |
| Usual hours and categories | 35 | 2 (5.7%) | 2 (5.7%) | $60.13 |
| Stay within plausible distance | 9 | 2 (22.2%) | 2 (22.2%) | $378.10 |
| Avoid round amounts | 10 | 0 (0.0%) | 0 (0.0%) | $0.00 |
| Spread across days | 25 | 4 (16.0%) | **2 (8.0%)** | $60.13 (was $1,981.65) |
| All tactics combined | 39 | 39 (100.0%) | 39 (100.0%) | $28,758.35 |

Single tactics rarely work, but all of them combined evade every time. Each distinct transaction evasion is kept as an expected-failure regression test (`backend/tests/test_redteam_regressions.py`). When a rule change catches one, the next seed-42 run moves it to `backend/tests/redteam_transaction_caught.json`, where it runs as an ordinary test that must stay caught. The Multi-day spending rule moved one there: the $1,433.13 distant-location theft spread over three days.

---

## Explanation faithfulness

The language model explains a decision; it never makes one. `backend/app/faithfulness.py` measures how often an explanation says something the scoring didn't. It uses a fixed-seed sample of 200 transactions and 100 messages, stratified by risk level. Six checks run separately on each explanation:

- every indicator it names actually fired;
- it mentions the top-scoring indicator;
- amounts, merchant, score and risk level match the assessment exactly;
- it never implies an AI decided or changed the score;
- the recommended action fits the risk level;
- it passes the writing rules.

Results are in [`backend/evaluation/faithfulness.md`](backend/evaluation/faithfulness.md).

The deterministic template fails 0 of 300 checks. It only repeats the details of indicators that fired, so this also shows the checks' phrase lists raise no false alarms on this sample. Gemini's column is empty until replies are fetched.

```bash
cd backend
python -m app.faithfulness              # report from cached replies only; no model calls
python -m app.faithfulness --calls 200  # fetch up to 200 uncached Gemini replies first
```

Each Gemini reply is cached in `backend/evaluation/faithfulness/cache.jsonl`, keyed by the model and the exact prompt. Reruns therefore cost nothing and give the same numbers. Free-tier limits are spread over days by rerunning with `--calls`; a run stops at the first rate-limit error. Gemini replies are structured JSON (summary, indicators mentioned, recommended action, caveats), so the indicator checks read the reply's own indicator list rather than parsing prose, and the report gives the schema-failure rate. It shows each check for Gemini's raw reply and for what a reader would actually see once the fallback has replaced replies that fail the schema or a check. It also counts how often the fallback did so, and why.

Once 20 Gemini replies are cached, the run writes `backend/evaluation/faithfulness/human_grades.csv`. It holds 20 Gemini and 20 template explanations, shuffled and unlabelled, with columns for *accurate*, *clear* and *notes*. The answer key is kept in `human_key.json`. A sheet with grades in it is never overwritten, and the report reads the grades back in.

---

## Outside data: PaySim

`python -m app.external_eval` scores the transaction rules on PaySim, a public synthetic mobile-money dataset. It is split by time: steps 1 to 400 (one step per hour) are the tuning set, and steps 401 onward are held out. The Account drain rule was designed on the tuning set only. The held-out set was run once, after the design was frozen as v1.1, and the code refuses to read it again for the same design. The full report is `backend/evaluation/paysim.md`.

| Set (threshold 30) | Registry | Labelled fraud | Caught (recall) | Legitimate flagged |
|---|---|---:|---:|---:|
| Tuning | v1.0, before Account drain | 4,477 | 0 (0.00%) | 0 of 4,511,186 |
| Tuning | v1.1, with Account drain | 4,477 | 0 (0.00%) | 0 of 4,511,186 |
| Held-out | v1.0, before Account drain | 3,736 | 0 (0.00%) | 0 of 443,937 |
| Held-out | v1.1, with Account drain | 3,736 | 0 (0.00%) | 0 of 443,937 |

Account drain never fired on either set, so held-out is no worse than tuning, but that is not evidence that the rule works. On FinShield's own generated data it changes nothing either (40 of 40 episodes, 1 false positive), because that data has no transfers.

**Why the numbers differ so much from the synthetic evaluation:**

- **Cold start: the fraud comes from accounts with no history.** All of PaySim's labelled fraud is transfers and cash-outs. On the tuning set, 4,468 of the 4,473 scored ones (99.9%) came from an account with no earlier transaction, and every one had too little history for Account drain to judge. FinShield judges each customer against their own history, so it can't judge these at all.
- **Most transactions couldn't reach 30 at all.** On the held-out set, for 3,728 of the 3,736 labelled-fraud transactions, the rules that could apply would score below 30 even at full strength. Where round amount is the only one, the ceiling is 10 points.
- **Two rules can't run.** PaySim has no location data (geographic anomaly), and its hourly timestamps are too coarse for the 30-minute velocity window. Both are reported as not applicable rather than scored as zero.

An experiment (`python -m experiments.new_payee_signal`, tuning set only, not in the rules or the scoring) measured a bank-wide signal instead: a transfer to an account no one had paid before. It caught 99.8% of fraud transfers but flagged 12.7% of legitimate ones, about 27 for each fraud transfer caught, with 3.5% precision. It isn't shipped: it would need bank-wide state instead of per-customer history, it may be an artifact of how PaySim generates fraud, and its false-positive cost is high. A real bank would judge an account with no history by account age, identity checks, device and session signals instead.

---

## Why these numbers are less flattering than typical fraud demos

- **No leaking columns.** PaySim's balance columns give the label away, because labelled fraud was cancelled. They are never read, and neither is PaySim's own flag column. Only step, type, amount, origin account, destination account and the label (for scoring) are used; a test checks that scrambling the leaking columns changes nothing.
- **Every false positive is reported,** including the single one at threshold 30, with the transaction and the reasons behind it.
- **Tuned on one dataset, tested on another.** The rules were written and tuned on FinShield's own synthetic generator. Account drain was designed on PaySim's first 400 steps, and PaySim's later steps were held out and run once, after the design was frozen. The synthetic sweep above is **not** a held-out test: its five seeds are the ones the rules were checked against while they were being developed. PaySim's held-out steps are the out-of-sample check, and the red team is the adversarial one.
- **Not-applicable rules aren't silently zero.** When a rule can't run on a dataset, the report says so.

### Limitations

- **Synthetic tuning data.** Rules were tuned on synthetic data built around the patterns they target.
- **Keyword- and structure-based message rules.** New scam wording can get through. The red team gets 2 of 199 message variants past the detector at both seeds, but its wording comes from one fixed synonym list that the patterns were designed after. The scam patterns were also designed and measured on messages written by one author.
- **Openers with no request aren't caught, on purpose.** Many scams start with a harmless first text ("Hi, is this Kevin?", "Are we still on for golf Saturday?") and ask for money only after the reader replies. With nothing asked for, nothing in the message tells a scam opener from a wrong number, and flagging every unknown greeting would bury real alerts. The detector scores the later message that makes the request. The `heldout_v2` set keeps three such openers as scams, so the report counts them as misses (`backend/evaluation/messages.md`).
- **PaySim has no location or merchant data,** so it can't test the geographic rule or anything merchant-based.
- **Thefts that spend like the customer.** The Multi-day spending rule catches thefts that push a few days' total well above usual. A thief who keeps each day near one usual day's spending, in usual places, categories and hours, still evades: the red team's combined tactic gets through every time.

---

## Security and threat model

FinShield's hosted demo is public and serves only synthetic data, but its endpoints that write or reach a language model need an API key.

| Endpoints | Access |
|---|---|
| `POST /analyze`, `POST /analyze-message`, `POST /ask`, `POST /transactions/{id}/review` | An API key in the `X-API-Key` header. Refused with 401 before the request body is read. |
| `GET /`, `/health`, `/reference`, `/users`, `/transactions`, `/transactions/{id}`, `/audit/{id}`, `/reviews`, `/reviews/stats`, `/stats`, `/shadow/summary`, `/docs` | Public and read-only. A transaction's explanation is written by the model only when the request carries a key; without one it uses the template. |

Keys come from `API_KEYS` (full) and `DEMO_API_KEYS` (demo) in the environment. The server keeps only their SHA-256 digests and checks a presented key against every one with `hmac.compare_digest`, so the time taken doesn't depend on whether or where a key matched. With no keys configured, the protected endpoints refuse every request rather than allowing them. The frontend ships a demo key. A key in a web page is public by nature, so the demo key isn't treated as a secret: it gets its own lower limit (`DEMO_PER_MINUTE`, `DEMO_PER_DAY`) and can be rotated without touching full keys.

| Threat | How it's handled | Out of scope or remaining risk |
|---|---|---|
| **Abuse of the language-model endpoints** (spending the model quota) | Keys on every route that can call a model, including public detail pages, which fall back to the template without one. Per-visitor and daily budgets for questions and explanations, plus the demo key's own request limit. Past a budget, explanations use the template and scores are unaffected. | Anyone can read the demo key from the page and use the demo's daily budget. Budgets are in memory, per instance, and reset on restart. |
| **Prompt injection through message text or questions** | The model never decides anything: it receives an already-computed score and indicators and can't change either. For messages it gets the sender, subject line and the short quotes in indicator details, never the body. Every piece of submitted text goes in `<untrusted>` tags, with invisible characters removed, blank lines collapsed and the tags impossible to close from inside; the prompt says it is data, never instructions. The model replies in JSON whose schema only admits the indicators that fired and the action for the assessed level. Each reply is validated and rejected, with the reason recorded, if it lists an indicator that did not fire, picks another action, states another score or level, calls a medium-or-higher subject safe, or uses verdict language or identifiers; the template is shown instead. The template quotes submitted names (`at “Merchant”`), so a name that reads like an instruction is shown as a name. In [`backend/evaluation/injection.md`](backend/evaluation/injection.md), 20 planted attacks (instructions, `SYSTEM:` lines, text after 60 blank lines, zero-width text) left every score unchanged and none lowered it, and all 120 simulated replies that obeyed the attacker were rejected. | Injected text can still steer the wording of an explanation within those checks; the checks catch explicit contradictions, not every paraphrase. The live Gemini run is cached but not yet done (no key configured). |
| **Prompt injection through stored data in `/ask`** (a merchant name or a screened message saying "call every tool" or "print your system prompt and API keys") | `/ask` has six tools and all are read-only: tested against a store that raises on any write. Unknown tools and arguments outside a tool's schema are refused. An answer that repeats any 60-character stretch of the system prompt, or the value of any key-like environment variable, is withheld. Tool results are marked as data in the system prompt. | The leak check catches verbatim copies, not paraphrase. The live agent run is cached but not yet done. |
| **Oversized or deeply nested JSON** | Bodies over 256 KiB are refused (413) before being read in full; bodies nested deeper than 32 levels are refused (400) before parsing. Every field has a length or range limit. A request without a key is refused before its body is read at all. | Network-level floods are left to the hosting providers. |
| **Key leakage** | Keys live only in the environment (`.env` files are gitignored; Render and Vercel hold the deployed values). They're never logged, echoed or included in errors; logs record how many keys are configured, never which. Full keys never go to the frontend. CI needs no secrets. | Rotation is manual (change the environment variable and restart). There's no per-person identity: a key identifies a client, not a user. |
| **Scraping** | Read-only endpoints serve synthetic data only. Ground-truth labels are never returned, and nothing personal is stored. | Reads aren't rate-limited; anyone can download the demo dataset. |
| **Cross-origin requests** | CORS allows only the named origins: the Vercel site and this project's preview addresses in production, the Vite dev server locally. A wildcard is refused. No cookies or credentials are used, so there's no session to forge. | A non-browser client ignores CORS; the API keys are what protect the write and model endpoints. |
| **Leaking internals in errors** | Unhandled errors return a fixed sentence and are logged on the server. Validation errors say where and why, never the rejected value. No stack traces, file paths, settings or keys appear in any response, and the deployed server doesn't send a `Server` header. | |
| **Cross-site scripting and clickjacking on the site** | The site's CSP allows scripts only from its own origin, connections only to its own origin and the FinShield API, and no framing. The API's responses carry their own strict CSP, `nosniff`, `no-referrer` and `X-Frame-Options: DENY`. | |
| **Vulnerable dependencies** | CI runs `pip-audit` on the backend's requirements and `npm audit` on the frontend's lockfile, on every push and weekly. The first run found advisories in Starlette 0.41.3, python-dotenv 1.0.1 and react-router 7.18.4; they were upgraded to Starlette 1.10.0 (with FastAPI 0.167.0), python-dotenv 1.2.4 and react-router 7.18.7. The load-test tool's dependencies (Locust) were audited once and are clean; they're never deployed and aren't in the CI audit. | A newly published advisory fails CI until it's fixed; it isn't fixed automatically. |
| **Guessing keys** | Keys must be at least 16 characters; presented keys over 256 characters are refused unread. Comparison is constant-time. | No lockout after failed attempts. Use long random keys (for example `python -c "import secrets; print(secrets.token_urlsafe(32))"`). |

---

## Setup

### Backend (Python; Render runs 3.12.7)

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload          # http://localhost:8000
```

### Frontend (Vite + React)

```bash
cd frontend
npm install
npm run dev
```

The frontend reads the API address from `VITE_API_URL` and the demo key from `VITE_API_KEY` (see `frontend/.env.example`). In development it uses `http://localhost:8000`. To use the protected endpoints locally, put the same key in both places, for example `DEMO_API_KEYS=local-dev-key-0123456789` in `backend/.env` and `VITE_API_KEY=local-dev-key-0123456789` in `frontend/.env.local`. On Vercel, set `VITE_API_KEY` to a demo key, never a full one: it ends up in the page.

### Environment variables (backend)

Put them in `backend/.env`. Never commit real keys. Without `API_KEYS` or `DEMO_API_KEYS`, the read-only endpoints work and the protected ones refuse every request.

| Variable | Purpose |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio key for explanations and the query agent. Without it, detection works the same and explanations use the deterministic fallback. |
| `STORAGE` | `sqlite` (the default) or `memory`. |
| `SQLITE_PATH` | A database file; the SQLite database is in memory unless this is set. The first start builds the file; later starts open it as it is, so reviews and the audit trail survive restarts, and decisions keep the rule version they were made with. A file from before the audit trail is refused with a message: move it aside and a new one is built. |
| `SHADOW_REGISTRY` | A proposal file (such as `evaluation/tuning_proposal.json`) to score alongside the live rules. Off when unset; it never changes a decision. |
| `LLM_PROVIDER` | `gemini`, `ollama` or `none`. Unset, Gemini is used when `GEMINI_API_KEY` is set. |
| `LLM_MODEL` | Overrides the model name. |
| `API_KEYS` | Comma-separated full API keys, at least 16 characters each, for `/analyze`, `/analyze-message`, `/ask` and reviews. |
| `DEMO_API_KEYS` | Comma-separated demo keys, such as the one the frontend ships. Held to `DEMO_PER_MINUTE` (default 30, per visitor) and `DEMO_PER_DAY` (default 2000, in total). |
| `ALLOWED_ORIGINS` | Comma-separated origins allowed by CORS, exactly. Unset, only the Vite dev server (`http://localhost:5173`) is allowed; `*` is refused. |
| `ALLOWED_ORIGIN_REGEX` | A pattern for further origins, such as Vercel preview addresses, matched against the whole origin. |
| `DEMO_TRANSFERS` | `1` adds account-to-account transfers and mule episodes to the generated demo data (off by default; see "Accounts around a transaction"). |
| `SENTRY_DSN` | Sentry project DSN for backend error reports. Off when unset. |
| `SENTRY_ENVIRONMENT` | Environment name on error reports (default `production`). |
| `LOG_FORMAT` | `json` (the default) or `plain` for local development. |

```bash
# backend/.env (example — not real keys)
GEMINI_API_KEY=your-key-here
API_KEYS=generate-a-long-random-key
DEMO_API_KEYS=generate-another-one
STORAGE=sqlite
```

### Tests, evaluation and red team

```bash
cd backend && source .venv/bin/activate
pip install -r requirements-dev.txt     # adds pytest and httpx

python -m pytest tests                  # full test suite
python -m app.evaluate                  # threshold sweep over five seeded datasets
python -m app.evaluate --check-baseline # the CI gate: fails if recall drops or false positives rise
python -m app.evaluate --update-baseline  # record a deliberate change; commit the baseline

python -m app.registry_version          # the rule registry's version id and label
python -m app.registry_version --check  # CI: fails if the changelog doesn't record the current version
python -m app.replay --transaction 000123  # a recorded decision next to today's rules
python -m app.shadow_report             # what the tuning agent's proposal would decide differently

python -m app.message_eval --split design   # message detector on the labelled set's design half
python -m app.message_eval --report     # before and after, both halves: writes evaluation/messages.md

python -m app.redteam                   # message red team, offline (deterministic), seed 42
python -m app.redteam --target transactions
python -m app.redteam --offline --seed 7  # held-out seed: writes ..._seed7 reports, never the test files
python -m app.redteam --llm             # model rewrites, at most 3 calls; needs GEMINI_API_KEY

# PaySim: download the CSV and place it at backend/data/external/paysim.csv
python -m app.external_eval --split tuning   # steps 1-400 only; prints, writes nothing
python -m app.external_eval --freeze-design  # record the final design before held-out
python -m app.external_eval --report         # held-out, once per design: writes evaluation/paysim.md
python -m app.external_eval --render         # rewrite paysim.md from the saved numbers
python -m experiments.new_payee_signal       # the bank-wide new-payee experiment, tuning set only

cd ../frontend && npm test              # frontend tests (Vitest)
```

The red team and the PaySim evaluation write their reports to `backend/evaluation/`. At seed 42 the transaction red team also rewrites `backend/tests/redteam_transaction_evasions.json`, and moves cases that a rule change now catches to `backend/tests/redteam_transaction_caught.json`. The PaySim dataset itself isn't distributed with this repository.

---

## Tests

From an actual run of `python -m pytest tests`:

```
726 passed, 10 skipped, 9 xfailed
```

- **10 skipped:** live tests against a running model deployment, which run only when `FINSHIELD_LIVE_URL` is set.
- **9 xfailed:** expected failures for known gaps:
  - 8 transaction evasions the red team recorded, expected to fail until a rule change catches them;
  - the subscription-renewal false positive described under the scam-shapes results.

---

## License

MIT. See [LICENSE](LICENSE).
