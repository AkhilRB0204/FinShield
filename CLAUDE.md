# FinShield

FinShield is fraud detection for people and small businesses who have been priced out of
enterprise security tooling. The backend lives in `backend/` (FastAPI, Python) and the
frontend in `frontend/` (Vite, React). Please read `frontend/DESIGN.md` before making any
change to the frontend; it explains the visual decisions and why they were made.

## How the system works

FinShield has two detection engines. The first scores transactions against each customer's
behavioral baseline: their usual amounts, categories, hours and locations. The second screens
messages, such as emails and texts, for the patterns that phishing and fraudulent
communications tend to share.

The two engines are built on one architecture, and that is deliberate. In both, rules fire as
weighted indicators, the indicators' points add up to a score between 0 and 100, and the same
constrained language-model layer explains the result. When you add a capability, fit it into
this architecture rather than building a parallel copy of it. If a shared component seems to
need changing before it can accept one engine's output, treat that as a sign the abstraction
is wrong, and fix the abstraction rather than the component.

## Principles we do not compromise on

**Detection is deterministic, and its numbers matter.** The same input must produce the same
score every time. Scores, severities, weights and level thresholds drive real decisions for
real people, so they are never approximated, rounded away or smoothed, and nothing random and
no model call ever enters the scoring path.

**The language model explains; it never decides.** It receives only the indicators that fired
and the score that has already been computed. It may not change a score, add or remove an
indicator, choose a risk level or decide an outcome. If the model is unavailable, detection
carries on as normal and a deterministic explanation is shown in its place.

**The query interface answers only from what its tools return.** It looks up data and runs the
engines through tools, and it never states a figure that did not come from one of them. When
the tools cannot answer a question, it says so plainly instead of guessing.

**Rule weights live in registries, as data.** Weights, thresholds and phrase lists belong in
the registries, never inside rule logic. A tuning agent will eventually read these registries
and propose changes to them, so they need to remain plain, serializable structures that anyone
can inspect.

**The evaluation harness can be called as a function.** It runs in-process, without needing a
command line or writing files, takes a registry (or a set of weights) and a dataset, and
returns metrics. The tuning agent will rely on it to check its own proposals.

## Routes

The application has exactly seven routes, and new features belong inside one of them rather
than on a page of their own. Please do not add routes.

| Route           | Purpose                                                                  |
| --------------- | ------------------------------------------------------------------------ |
| `/`             | An overview of FinShield, the orbit view and the evaluation summary      |
| `/dashboard`    | Risk distribution, indicators triggered and spend by category            |
| `/transactions` | The transaction table, cases and customer confirmations needing follow-up |
| `/txn/:id`      | One transaction: score panel, explanation, orbit, audit and review       |
| `/analyze`      | Score a transaction you type in                                          |
| `/screen`       | Screen an email or text message                                          |
| `/ask`          | The analyst chat                                                         |

## Writing for the people who use it

**Never show a snake_case identifier to a user.** Rule names, enum values, field names, tool
names and ids such as `card_testing`, `gift_cards`, `search_transactions` and `user_009` must
be mapped to readable labels ("Card testing", "Gift cards", "Search transactions",
"Customer 009") before anyone sees them. This applies to API responses intended for display,
to interface copy, and to everything a language model writes.

**Never state that something is fraud.** FinShield assesses risk; it does not deliver
verdicts, whether about a transaction or a message. Describe what the assessment found: "high
risk", "flagged for review", "consistent with card-testing patterns", "matches the pattern of
an account-suspension notice". Avoid "this is fraud", "fraudulent" and "this is a phishing
email". Every prompt we send to a model must hold it to the same standard.

The `is_fraud` field in the synthetic data is ground truth for evaluation and nothing else. It
is never shown to a user and never sent to a model.

## Where things live

The backend modules are all in `backend/app/`:

| Module                                        | Responsibility                                                                  |
| --------------------------------------------- | ------------------------------------------------------------------------------- |
| `models.py`                                   | Domain models: `Transaction`, `UserProfile`, `FraudFlag`, `RiskAssessment`, `ExplanationSubject` |
| `scoring.py`                                  | Turns flags into a score for both engines: summed points, compound multiplier, cap |
| `rules.py`, `detection.py`                    | The transaction registry and the rules that read it                             |
| `baseline.py`                                 | Baseline strength: how many prior transactions stand behind a score (strong, limited, insufficient). Display only; no score depends on it |
| `message_rules.py`, `message_detection.py`    | The message registry and the rules that read it                                 |
| `explainer.py`                                | The explanation layer. Each engine describes its own subject, so the explainer never needs to know which engine produced the flags |
| `privacy.py`                                  | Takes personal details out of text before it reaches a language model |
| `untrusted_text.py`                           | Makes text copied from what was assessed safe to show or to quote |
| `llm.py`                                      | Which language model writes explanations and answers (Gemini, or Ollama for local development) |
| `auth.py`                                     | API keys (`API_KEYS`, `DEMO_API_KEYS`, and `PROXY_API_KEYS` for the site's proxy, the only key that may vouch for a visitor's address) for the routes that write or reach a model, compared in constant time; every route that is not a GET must be listed there |
| `limits.py`                                   | Per-visitor and daily budgets for model calls. Scoring never spends one          |
| `ask.py`                                      | The query interface's tools and tool-use loop                                   |
| `agent.py`                                    | The analyst chat (`POST /ask/chat`): a multi-turn assistant that investigates with read-only tools and cites what they return |
| `agent_tools.py`                              | The analyst's read-only tools |
| `generator.py`                                | The deterministic synthetic dataset (`generate_dataset`). Its 90 days end yesterday; the same seed gives the same scores on any day, only the dates move |
| `pipeline.py`                                 | The scoring pipeline both stores run when they are built from a dataset |
| `repository.py`                               | The `TransactionRepository` protocol the API depends on, and the in-memory store |
| `registry_version.py`                         | The transaction registry's version id (a hash of everything that can change a decision) and its label from `backend/rules_changelog.md` |
| `audit.py`, `replay.py`                       | The append-only audit trail of decisions, and replaying one against the current rules (`python -m app.replay --transaction <id>`) |
| `shadow.py`, `shadow_report.py`               | Shadow mode (`SHADOW_REGISTRY`): scores with a proposed registry alongside the live one and reports what would change. It never writes to the live store or changes a response |
| `reviews.py`                                  | Analyst review stats: number reviewed, precision on reviewed flags, false positives by the rules that fired. Reviews never change a score |
| `cases.py`                                    | Case investigation: groups a customer's flagged transactions within `CASE_WINDOW_HOURS` (default 48) of each other into cases, status transitions, the cited case summary (model draft checked for a citation on every sentence, else a template), and closing, which writes review labels. Never changes a score |
| `confirmations.py`                            | Simulated customer confirmations: a template message for each stored transaction at or above `CONFIRMATION_THRESHOLD` (the high-risk boundary), answered once with an HMAC token; answers become labels with source "customer", "no" escalates the case, and unanswered ones expire after `CONFIRMATION_EXPIRY_HOURS` (24) for analyst follow-up. Nothing is sent and no model is called |
| `sql_repository.py`                           | The SQL store (SQLite): customers, transactions, assessments and flags tables. Chosen with `STORAGE=sqlite` (default) or `memory`; both must return identical results |
| `enrichment.py`                               | Facts that need bank-wide state (`destination_first_seen`: has anyone paid this account before), set on each transaction before scoring so rules never read bank-wide state. Stores keep the value on the transaction and in each audit record; replay uses the recorded value |
| `paysim_shadow.py`                            | PaySim shadow evaluation of the bank-wide new-payee signal (`SHADOW_RULES` in `rules.py`, never live): tuning runs, the shadow design freeze, one held-out run and its acceptance criteria |
| `graph.py`                                    | The accounts around a transaction (`GET /transactions/{id}/neighborhood`): who else paid the same payee and who else the customer paid in the 7 days before, from earlier transactions only. Context for the case page; no rule reads it |
| `monitoring.py`                               | Request ids (`X-Request-ID` on every response and log line), JSON logs that never include an exception's message or a configured secret, and Sentry error reports (`SENTRY_DSN`) rebuilt to hold only the error type, frames, route template and request id |
| `memdebug.py`                                 | Logs memory before and after each startup step when `MEM_DEBUG=1`; off by default |
| `lru.py`                                      | Bounded, thread-safe containers for in-process caches |
| `drift.py`                                    | Drift report (`python -m app.drift`): the last 7 days' risk scores (population stability index) and indicator firing rates against a baseline week; settings in `DRIFT_SETTINGS` |
| `evaluate.py`                                 | The evaluation harness (`evaluate`, `sweep`): episode recall and false positives on seeded synthetic data |
| `message_eval.py`                             | The message detector's harness (`evaluate_messages`): recall, precision and false positives per type on the labelled synthetic set in `backend/evaluation/messages/` (design half and held-out half) |
| `external_eval.py`                            | Evaluates the transaction rules on PaySim, an external synthetic mobile-money dataset |
| `agent_eval.py`                               | Evaluation of the analyst chat: tool use, citations and injection resistance |
| `injection_eval.py`                           | Prompt-injection evaluation for the explainer and the query interface |
| `faithfulness.py`                             | Explanation faithfulness: how often an explanation says something the scoring didn't |
| `model_comparison.py`                         | Explanation options compared on quality, speed and cost |
| `gemini_fetch.py`                             | Fetches live Gemini replies for the evaluations a day at a time, within the free tier's daily limit |
| `redteam.py`                                  | Red-team agent: tries to slip synthetic attacks past the detectors and reports what got through |
| `tuning_agent.py`                             | Tuning agent: proposes transaction rule-weight changes and verifies them; never applies them |
| `main.py`                                     | The app, its middleware (keys, headers, body limits) and the ordered `ROUTES` list that registers every route |
| `deps.py`                                     | Shared by the routers: the store and shadow dependencies, shared response models and the explanation cache |
| `routers/`                                    | The API routes, one router per area: transactions, messages, reviews, cases, customers, ask, health |

Tests live in `backend/tests/`: `test_sql_repository.py` checks that the two stores agree, and
`stress/` covers extreme input, model misbehaviour, budgets and load without a model key.

## Running it locally

To run the backend:

```bash
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload

# Reproduce the detector's numbers (threshold sweep over five seeded datasets)
python -m app.evaluate

# Tests: requirements-dev.txt adds pytest and httpx (FastAPI's TestClient needs it)
pip install -r requirements-dev.txt && python -m pytest tests
```

A `GEMINI_API_KEY` in `backend/.env` is optional.
Without one, detection works exactly the same and explanations fall back to their deterministic
form.

To run the frontend:

```bash
cd frontend
npm install
npm run dev
```

The frontend calls the API through `/api` on its own origin: a Vercel function
(`frontend/api/proxy.js`) forwards the paths the frontend uses and adds the key from the
server-side `FINSHIELD_API_KEY`, so no key is ever in the page. Locally the dev server runs the
same handler against `FINSHIELD_API_URL`, which defaults to `http://localhost:8000`.
