# FinShield

[![CI](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml/badge.svg)](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml)

FinShield scores card transactions and screens messages for fraud and scam risk with deterministic rules, so the same input always gets the same score and every point traces to a named rule. A language model explains results and investigates through read-only tools, but it never sets a score, adds or removes a flag, or decides an outcome.

- **Live demo:** https://finshield-mu.vercel.app
- **API:** https://finshield-api-av4h.onrender.com ([health check](https://finshield-api-av4h.onrender.com/health), [OpenAPI docs](https://finshield-api-av4h.onrender.com/docs))
- Rules registry: **v1.2** ([`rules_changelog.md`](backend/rules_changelog.md))

## Headline numbers

All of these come from synthetic or public data, not real fraud.

- **40 of 40** planted theft episodes are caught across five seeded datasets at the review threshold of 30 ([`baseline.json`](backend/evaluation/baseline.json)).
- **1 of 28,067** ordinary transactions in those datasets is flagged by mistake ([`baseline.json`](backend/evaluation/baseline.json)).
- **30 of 31** held-out scam messages are caught, with **0 of 31** legitimate messages flagged ([`messages.md`](backend/evaluation/messages.md)).
- **2 of 199** red-team message variants still get past the detector at the held-out seed 7 ([`redteam_before_after.md`](backend/evaluation/redteam_before_after.md)).
- **43 of 186** red-team transaction variants still get past the rules at seed 7 ([`redteam_before_after.md`](backend/evaluation/redteam_before_after.md)).
- **0 of 3,736** held-out labelled-fraud transactions (all types) are caught on PaySim, a public mobile-money dataset ([`paysim.md`](backend/evaluation/paysim.md)).
- **19 of 19** analyst chat questions use the right tools in a live Gemini run of the agent eval, with 18 of 18 citations valid and 5 of 5 planted injections resisted ([`agent_live.md`](backend/evaluation/agent_live.md)).

**The cold-start blind spot.** FinShield judges each customer against their own history, so it cannot judge an account that has none. On PaySim, the 3,736 held-out labelled-fraud transactions include 3,724 transfers and cash-outs, and 3,716 of those 3,724 came from an account with no earlier transaction at all, which is why recall there is zero. A real bank would cover new accounts with account age, identity checks and device signals, which FinShield doesn't have.

## Run it locally

```bash
cd backend && python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && uvicorn app.main:app --reload   # API on http://localhost:8000
cd ../frontend && npm install && npm run dev                          # in a second terminal: http://localhost:5173
```

Detection works without any keys. To use the endpoints that write or call a model, put the same key in `backend/.env` (`PROXY_API_KEYS=local-dev-key-0123456789`) and `frontend/.env.local` (`FINSHIELD_API_KEY=local-dev-key-0123456789`). The dev server's copy of the site's proxy adds it to requests; the page never sees it. A `GEMINI_API_KEY` is optional; without one, explanations use the deterministic template.

Tests: `cd backend && pip install -r requirements-dev.txt && python -m pytest tests`, and `cd frontend && npm test`.

---

## Architecture

```mermaid
flowchart LR
    UI["React frontend<br/>(Vite, on Vercel)"] --> MAIN["main.py<br/>app, middleware, one ordered ROUTES list<br/>registered with app.add_api_route"]
    MAIN --> ROUTERS["backend/app/routers/<br/>transactions, messages, reviews,<br/>cases, customers, ask, health"]
    ROUTERS --> DEPS["deps.py<br/>store and shadow dependencies,<br/>shared views, explanation cache"]

    ROUTERS --> TX["Transaction engine<br/>detection.py"]
    ROUTERS --> MSG["Message engine<br/>message_detection.py"]
    TX --> SC["scoring.py<br/>points, compound bonus, caps"]
    MSG --> SC
    SC --> REG[("Rule registries as data<br/>rules.py, message_rules.py")]

    DEPS --> REPO[("Store: SQLite or in-memory")]
    REPO --> PIPE["pipeline.py<br/>one scoring pipeline for both stores"]
    PIPE --> TX

    ROUTERS --> EXP["explainer.py"]
    EXP --> LLM["Gemini"]
    EXP -.->|"no key, over budget, error or failed check"| TPL["Deterministic template"]

    ROUTERS --> CHAT["/ask/chat: agent.py<br/>read-only tools in agent_tools.py"]
    ROUTERS --> ONE["/ask: ask.py<br/>includes list_rules and screen_message"]
    CHAT --> LLM
    ONE --> LLM
    CHAT --> REPO
    ONE --> REPO

    subgraph OFFLINE["Offline tools (command line, never in a request)"]
        RT["Red team<br/>redteam.py"]
        EV["Evaluation<br/>evaluate.py, external_eval.py,<br/>message_eval.py, agent_eval.py"]
        TU["Tuning proposal<br/>tuning_proposal.md"]
    end
    RT --> TX
    RT --> MSG
    EV --> TX
    EV --> MSG
```

- **Routes.** `main.py` creates the app and registers every route from `backend/app/routers/` with the public `app.add_api_route`, from one ordered `ROUTES` list. Shared pieces live in `deps.py`.
- **One pipeline for both stores.** The SQLite and in-memory stores build themselves through the same `score_dataset` in `pipeline.py`, and a test checks they return identical results.
- **Two agents.** The chat (`POST /ask/chat`) investigates with read-only tools. The older single-question endpoint (`POST /ask`) has six tools, including `list_rules` and `screen_message`.
- **Explainer.** The model gets the computed score and only the indicators that fired. With no key, over budget, on error, or when a reply fails a check, a deterministic template is shown instead.

### Pages

| Page | Path | What it shows |
|---|---|---|
| Home | `/` | What FinShield is, the top transaction's customer on the orbit view, the evaluation summary |
| Dashboard | `/dashboard` | Risk distribution, indicators triggered and spend by category |
| Transactions | `/transactions` | The transaction table, cases and customer confirmations needing follow-up |
| Transaction | `/txn/:id` | One transaction: score panel, explanation, orbit, audit and analyst review |
| Case | `/transactions?case=…` | A case opens inside the Transactions page: timeline, accounts around it, summary and closing |
| Analyze | `/analyze` | Score a transaction you type in |
| Screen | `/screen` | Screen an email or text message |
| Ask | `/ask` | The FinShield analyst chat |

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| Backend | Python, FastAPI, Uvicorn, Pydantic | Typed request and response models, validated at the edge |
| Detection | Deterministic rules, weights as data | Same input, same score; a tuning agent can read and propose registry changes |
| Storage | SQLite or in-memory | No database server to run; both stores must return identical results |
| AI | Gemini through the OpenAI SDK, optional Ollama | One code path for both providers; it only explains, and detection runs without it |
| Frontend | React, React Router, Vite, plain SVG | Charts and the orbit view need no charting library |
| Testing | pytest, Vitest, Testing Library | Backend and frontend tests run without a model key |
| CI | GitHub Actions | Tests and pip-audit on every push |
| Hosting | Render and Vercel | A long-running Python service for the API; a static host for the built frontend |
| Monitoring | JSON logs with request IDs, optional Sentry (backend and frontend) | Trace any request by its id; backend error reports carry no exception messages or secrets |

---

## Scoring

Each rule that fires adds **points = weight × severity**, where severity runs from 0 to 1. Weights, thresholds and phrase lists are data in the registries (`backend/app/rules.py`, `backend/app/message_rules.py`); the rule code holds no numbers of its own.

- **Review threshold: 30**, for both engines. Scores at or above it are flagged for review. Risk levels: low below 25, medium 25 to below 50, high 50 to below 75, critical 75 and above.
- **Compound bonus.** When 3 or more rules fire, the summed points are multiplied by 1.08 for 3, 1.16 for 4, 1.24 for 5 and 1.30 for 6 or more, then capped at 100.
- **Uncorroborated cap.** Amount anomaly, category mismatch and round amount only describe the purchase itself. A transaction flagged by those alone is held at 45: enough for review, but only a combination with an independent signal reaches high or critical. Message rules all count as independent.
- **Travel suppression.** A travel-category purchase makes being away from home expected for the next 7 days, so the geographic rule stays silent on distance. Travel faster than 500 mph is still flagged.
- **Versions, audit and replay.** Each registry version's id is a hash of everything that can change a decision, labelled in [`rules_changelog.md`](backend/rules_changelog.md); CI fails if the rules change without an entry. Every decision is recorded append-only with its version, and `python -m app.replay --transaction <id>` or `GET /audit/{id}` compares a recorded decision with today's rules.

The transaction rules are amount anomaly, micro amount, velocity, unusual hour, category mismatch, geographic anomaly, round amount, daily spend spike, multi-day spending, new category burst and account drain. The message rules are urgent language, sensitive request, suspicious link, sender anomaly, known scam pattern, cryptocurrency request and disguised text.

---

## Ask the analyst

The FinShield analyst (`/ask`, `POST /ask/chat`) answers questions about the demo data and shows the steps it took. It explains and investigates; it can't change a score, flag or unflag anything, confirm or close a case, or contact anyone.

- **Read-only tools:** get a transaction, search transactions, explain a score, a customer's history, get a case, list cases, dashboard totals, and **what-if**. Every tool runs against a read-only view of the store.
- **What-if** re-scores a copy of a transaction with a changed amount, hour, city or category through the real rules engine, and never stores it. It reports which indicators still fire and their points. If the copy is still at or above 30, it re-scores once more with one change aimed at the largest remaining indicator, taken from the customer's baseline, and says whether that gets below 30.
- **At most 4 lookups per answer.** Past that, one last model call writes the answer from what was found, and the reply says it stopped early.
- **Citations are checked.** Every transaction, case or customer an answer names must have come from a tool in that answer, and every figure must match a tool result; otherwise the answer is withheld.
- **Requests to act** ("mark this as fraud", "close the case") get a fixed reply that analysts make that decision, with a link to the review screen.
- **Daily budget:** 15 answers a day on the demo key and a ceiling of 60 model calls a day. Past that, starter questions are answered from the rules engine and labelled as such.
- **Shield face avatar.** The analyst's avatar is a shield face whose visor shows its state: idle, thinking, answering or unavailable.

---

## Evaluation

- **CI gate.** `python -m app.evaluate --check-baseline` scores five seeded datasets (seeds 42, 7, 1234, 2026, 99) and fails if episode recall drops or false positives rise against [`baseline.json`](backend/evaluation/baseline.json). Those seeds were used while writing the rules, so this is a regression check, not a held-out test.
- **PaySim.** Split by time: steps 1 to 400 for tuning, the rest held out and run once after the design was frozen. PaySim's balance columns give the label away, so they are never read, and neither is its own fraud flag. Held-out recall at 30 is 0 of 3,736, with 0 of 443,937 legitimate transactions flagged ([`paysim.md`](backend/evaluation/paysim.md)).
- **Red team** (`python -m app.redteam`, offline). Seed 42 finds problems and seed 7 is held out. After the latest fixes, 2 of 199 message variants evade at both seeds, and 46 of 171 (seed 42) and 43 of 186 (seed 7) transaction variants evade. Combining every tactic still evades every time ([`redteam_before_after.md`](backend/evaluation/redteam_before_after.md)).
- **Held-out message sets.** The labelled set's held-out half: 30 of 31 scams caught, 0 of 31 legitimate flagged. heldout_v2, scored once: 23 of 27 scams caught, 0 of 13 legitimate flagged. heldout_v3 (code theft, identity numbers, advance payment): 13 of 16 scams caught after its fix, 0 of 9 legitimate flagged ([`messages.md`](backend/evaluation/messages.md)).
- **Independent tester.** Dec 11: 9 of 10 of their scams caught. Dec 18: 6 of 10, with a gap since fixed. 0 legitimate messages flagged. Their messages are not in this repository.

The same author wrote the rules and the labelled and held-out sets, so even the held-out numbers are optimistic about real scammers.

---

## Cases, confirmations, evaluation summary and the orbit view

- **Case investigation.** A customer's flagged transactions within 48 hours of each other form a case, opened from the Transactions page. A case shows a timeline, the accounts around it (who else paid the same payee in the 7 days before), and a summary the model drafts only if every sentence carries a citation; otherwise a template is used. Closing a case writes review labels. Nothing here changes a score.
- **"Was this you?" confirmations.** Each stored transaction at or above the high-risk boundary gets a template message in the customer's inbox, answered once with a signed token. Answers become labels; "no" escalates the case, and unanswered ones expire after 24 hours for analyst follow-up. Nothing is sent and no model is called.
- **Evaluation summary.** Home shows the headline numbers, read at build time from the committed files in `backend/evaluation/`.
- **The orbit view.** A customer's 100 most recent transactions on a dial. Angle is the time of day, clockwise from 00:00 at the top. Distance outward from the dashed "usual" ring is the risk score, from score 0 on the ring to 100 at the outer edge, and a solid ring marks the review threshold of 30.

---

## Design

- **Mission control.** Navy instrument bands, plates with seams, scales with tick marks and orbits; every visual encodes data. The rules and tokens are in [`frontend/DESIGN.md`](frontend/DESIGN.md).
- **Night watch.** An opt-in dark theme from the header toggle, remembered in the browser; the default stays light.
- **Accessibility.** Text and graphic colour pairs are checked against WCAG 2.2 AA contrast in both themes. Focus is always visible, tap targets are at least 44 px, risk is always written out rather than shown by colour alone, and motion stops under `prefers-reduced-motion`.

---

## Reliability and deployment

- **Model calls.** Each call has a 60-second timeout and at most 1 retry, and each answer has a 90-second deadline across all its calls.
- **Bounded caches.** The explanation cache holds at most 10,000 entries and its per-key locks at most 1,024.
- **Memory guard.** A CI job starts the API exactly as Render does and fails if peak memory passes 300 MB (Render's free limit is 512 MB), on the default image and on SQLite 3.34.1 and 3.40.1.
- **Hosting.** The API runs on Render's free plan ([`render.yaml`](render.yaml)) and the site on Vercel ([`frontend/vercel.json`](frontend/vercel.json)).
- **Backend env vars (Render):** `GEMINI_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL`, `API_KEYS`, `DEMO_API_KEYS`, `PROXY_API_KEYS`, `DEMO_PER_MINUTE`, `DEMO_PER_DAY`, `ALLOWED_ORIGINS`, `ALLOWED_ORIGIN_REGEX`, `STORAGE`, `SQLITE_PATH`, `ASK_PER_MINUTE`, `ASK_PER_DAY`, `ASK_CHAT_PER_MINUTE`, `ASK_CHAT_ANSWERS_PER_DAY`, `ASK_CHAT_MODEL_CALLS_PER_DAY`, `EXPLAIN_PER_MINUTE`, `EXPLAIN_PER_DAY`, `CONFIRMATION_SECRET`, `SHADOW_REGISTRY`, `SENTRY_DSN`, `LOG_FORMAT`.
- **Site env vars (Vercel):** `FINSHIELD_API_URL` and `FINSHIELD_API_KEY`, read only by the proxy function on the server, and `VITE_SENTRY_DSN`, the one build-time value in the page.

### The API proxy: no key reaches the browser

The browser never talks to the API directly. It calls `/api/...` on the site's own origin, and a Vercel function ([`frontend/api/proxy.js`](frontend/api/proxy.js)) forwards the request to the API on Render, adding the API key on the way.

- **Where the key lives.** On Vercel it is `FINSHIELD_API_KEY`, a server-side variable with no `VITE_` prefix, so Vite never builds it into the page. On Render it is listed in `PROXY_API_KEYS`. CI builds the site with marker values and fails if a marker, the retired build-time key variable or an `X-API-Key` header shows up in the built files or source maps.
- **Only the site's own endpoints.** The proxy forwards the GET and POST paths the frontend calls and answers 404 to anything else, such as `/docs` or `/audit`. It passes the API's status codes and JSON bodies back unchanged, and passes the analyst chat's event stream through as it arrives.
- **Per-visitor limits still work.** The proxy sends the visitor's address, as Vercel's edge recorded it, in `X-FinShield-Visitor-IP`. The API believes that header only on a request whose key is in `PROXY_API_KEYS`, and only if it holds a valid IP address ([`limits.visitor`](backend/app/limits.py), checked in the key middleware in [`main.py`](backend/app/main.py)). A browser can't set it: the proxy replaces whatever the browser sent, and a request with any other key, or none, is limited by its own connection address as before.
- **CORS is unchanged.** The API still allows the Vercel origin, but the site no longer needs it, since the browser only calls its own origin.
- **`STORAGE=memory` on Render.** It is set in the Render dashboard, which overrides the `sqlite` value in `render.yaml`, because Render's free instance ran out of memory at startup with the SQLite store. The demo regenerates its data on every start, so the in-memory store loses nothing.

## Privacy

The hosted demo is for synthetic data only. Don't enter real financial or personal information.

- **What is sent to Google Gemini.** For an explanation: the computed score, the indicators that fired with their short quotes, and the transaction's merchant, amount and place, or a message's sender and subject line (never its body). For the analyst: your question, earlier turns in the conversation and the results of its lookups.
- **What is redacted first.** Before any of that reaches the model, card numbers (13 to 19 digits that pass the Luhn check), bank account and routing numbers, SSNs, email addresses, phone numbers and street addresses are replaced with placeholders such as "(card number removed)". Scoring runs on the original text, so scores never change. When anything was removed, the page says "Personal details were hidden from the AI". Redaction is pattern-based, so it can miss details written in unusual forms.
- **What is never stored or logged.** `POST /analyze`, `POST /analyze-message` and `POST /ask/chat` don't store request bodies or write them, or any model prompt, to the logs; logs hold request ids, timings and status. A test fails if a body or prompt appears in the logs. Two exceptions: analyst answers are kept in memory so an identical question can be answered again without a model call, and with shadow mode on (`SHADOW_REGISTRY`, off by default) checks sent to `/analyze` are scored and kept in the shadow store.
- **Human review.** The demo uses Gemini's free tier, whose terms allow Google to use prompts and replies to improve its products, including review by people. That is why the demo is for synthetic data only.

## License

MIT. See [LICENSE](LICENSE).
