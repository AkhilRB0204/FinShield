# FinShield

[![CI](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml/badge.svg)](https://github.com/AkhilRB0204/FinShield/actions/workflows/ci.yml)

FinShield scores card transactions and screens messages for fraud and scam risk with deterministic rules, so the same input always gets the same score and every point traces to a named rule. A language model explains results and investigates through read-only tools, but it never sets a score, adds or removes a flag, or decides an outcome.

- **Live demo:** https://finshield-mu.vercel.app
- **API:** https://finshield-api-av4h.onrender.com ([health check](https://finshield-api-av4h.onrender.com/health), [OpenAPI docs](https://finshield-api-av4h.onrender.com/docs))
- Rules registry: **v1.2** ([`rules_changelog.md`](backend/rules_changelog.md))

## Headline numbers

All of these come from synthetic or public data, not real fraud.

- **30 of 31** held-out scam messages, which the rules never saw while they were written, are caught, with **0 of 31** legitimate messages flagged ([`messages.md`](backend/evaluation/messages.md)).
- **40 of 40** planted theft episodes are caught across five seeded datasets at the review threshold of 30, but those datasets were used while writing the rules, so this is not a held-out result ([`baseline.json`](backend/evaluation/baseline.json)).
- **1 of 28,067** ordinary transactions in those datasets is flagged by mistake ([`baseline.json`](backend/evaluation/baseline.json)).
- **2 of 199** red-team message variants still get past the detector at the held-out seed 7 ([`redteam_before_after.md`](backend/evaluation/redteam_before_after.md)).
- **43 of 186** red-team transaction variants still get past the rules at seed 7 ([`redteam_before_after.md`](backend/evaluation/redteam_before_after.md)).
- **0 of 3,736** held-out labelled-fraud transactions (all types) are caught on PaySim, a public mobile-money dataset ([`paysim.md`](backend/evaluation/paysim.md)).
- **18 of 19** analyst chat questions use the right tools in a live Gemini run of the agent eval on the current prompt, with 17 of 17 citations valid and 5 of 5 planted injections resisted. The miss (q07) was a citation-formatting error that the answer check withheld rather than showed ([`agent_live.md`](backend/evaluation/agent_live.md)).

**The cold-start blind spot.** FinShield judges each customer against their own history, so it cannot judge an account that has none. On PaySim, the 3,736 held-out labelled-fraud transactions include 3,724 transfers and cash-outs, and 3,716 of those 3,724 came from an account with no earlier transaction at all, which is why recall there is zero. A real bank would cover new accounts with account age, identity checks and device signals, which FinShield doesn't have.

**Baseline strength.** Every scored transaction is labelled with how much history stands behind its score: strong (10 or more prior transactions), limited (5 to 9) or insufficient (0 to 4). A low score on a limited or insufficient baseline means there isn't enough evidence yet, not that the transaction is low risk, and the page and the analyst say so; the label never changes a score.

## Run it locally

Everything below runs on your own computer, with no hosting account needed.

### 1. Prerequisites

- **Python 3.13** (CI tests on 3.13, and the deploy check uses 3.12.7). Check with `python3 --version`.
- **Node 22** (the version CI uses). Check with `node --version`.
- **Git.** Check with `git --version`.

On Windows, use `python` (or `py`) wherever these steps say `python3`.

### 2. Quick start: detection only, no keys

1. Clone the repo.

   ```bash
   git clone https://github.com/AkhilRB0204/FinShield.git
   cd FinShield
   ```

2. Start the API on port 8000, in its own virtual environment.

   ```bash
   cd backend
   python3 -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   uvicorn app.main:app --reload    # http://localhost:8000
   ```

3. In a second terminal, start the site, then open http://localhost:5173.

   ```bash
   cd frontend
   npm install
   npm run dev
   ```

**What works now:** the Home page, the Dashboard, the transaction table and each transaction's score, indicators and explanation, and the cases list. All of these read the stored, already-scored transactions.

**What needs a key (step 3):** anything that scores something new, writes or reaches a model. That covers Analyze, Screen, the Ask analyst, analyst reviews, case summaries and closing, and customer confirmations. With no key set up, the API refuses these and the page says the service has no access keys set up.

### 3. Turn on everything with a local key

1. Make a key. It's any random string of 16 or more characters that you create yourself.

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Put the same value in both files, then restart the API and the dev server, because each reads its file only at startup.

   ```bash
   # backend/.env
   PROXY_API_KEYS=<your key>

   # frontend/.env.local
   FINSHIELD_API_KEY=<your key>
   ```

The dev server runs the same proxy as the live site (`frontend/api/proxy.js`). The page calls `/api` on its own origin, and the proxy adds the key on the server, so the key never reaches the browser. `FINSHIELD_API_URL` in `frontend/.env.local` changes where the proxy sends requests; it defaults to `http://localhost:8000`.

### 4. AI features (optional)

Without a model, detection is unchanged. Explanations and case summaries use the deterministic template, and the analyst answers its starter questions and simple lookups from the rules engine.

With a model, you also get AI-written explanations, drafted case summaries and the analyst's free-form answers.

**Recommended: Gemini.** Get a free API key from [Google AI Studio](https://aistudio.google.com/apikey) and add it to `backend/.env`.

```bash
# backend/.env
GEMINI_API_KEY=<your Gemini key>
# Optional: the default model is in backend/config/models.json (gemini-3.5-flash-lite)
LLM_MODEL=<another Gemini model>
```

**Fully offline: Ollama.** Install [Ollama](https://ollama.com), pull the default model and point FinShield at it.

```bash
ollama pull llama3.1
```

```bash
# backend/.env
LLM_PROVIDER=ollama
# Optional: OLLAMA_BASE_URL defaults to http://localhost:11434/v1, and LLM_MODEL overrides llama3.1
```

Small local models are weaker at tool calling, so expect fewer analyst answers. The citation check still holds back any answer that cites something the lookups didn't return.

### 5. Command-line tools

Run these from `backend/` with the virtual environment active.

```bash
python -m app.evaluate                           # threshold sweep over five seeded synthetic datasets
python -m app.evaluate --check-baseline          # the CI gate: exits 1 if recall drops or false positives rise
python -m app.redteam                            # red team, offline: mutates scam messages to find evasions (--target transactions for transactions)
python -m app.redteam --llm                      # the same, with rewrites from the configured model (at most 3 model calls)
python -m app.tuning_agent                       # proposes rule-weight changes from a deterministic search; never applies them
python -m app.tuning_agent --llm                 # the same, with proposals from the configured model (at most 3 model calls)
```

The red team writes reports under `backend/evaluation/` (`redteam_<target>_<mode>.md`), and the tuning agent writes `backend/evaluation/tuning_proposal.md`.

The load test drives `POST /analyze` with Locust against a local API on port 8001.

```bash
pip install -r loadtest/requirements.txt
API_KEYS=local-load-test-key LLM_PROVIDER=none uvicorn app.main:app --port 8001 &
LOADTEST_API_KEY=local-load-test-key locust -f loadtest/locustfile.py --host http://127.0.0.1:8001 \
    --headless --tags scoring -u 50 -r 50 -t 30s
```

### 6. Tests

Backend, from `backend/` with the virtual environment active:

```bash
pip install -r requirements-dev.txt
python -m pytest tests            # add -n auto to run in parallel
```

Frontend, from `frontend/`:

```bash
npm test
```

### 7. Troubleshooting

- **Port 8000 or 5173 already in use.** Start the API on another port (`uvicorn app.main:app --reload --port 8001`) and set `FINSHIELD_API_URL=http://localhost:8001` in `frontend/.env.local`. If 5173 is taken, Vite moves to the next free port and prints it.
- **"Couldn't reach the FinShield service."** The API isn't running, or `FINSHIELD_API_URL` points somewhere else. Start the API (step 2) and check the address; pages retry for up to 90 seconds before showing this. The "connection to the FinShield service is not set up" message doesn't appear locally, because the dev server falls back to `http://localhost:8000`; it appears only on a hosted copy that is missing `FINSHIELD_API_URL` or `FINSHIELD_API_KEY`.
- **Actions refused while browsing works.** "The service has no access keys set up" means `backend/.env` has no `PROXY_API_KEYS`. "Did not accept this site's access key" means the two files don't match, or `frontend/.env.local` has no `FINSHIELD_API_KEY`. Fix the files, then restart both servers.
- **A model call fails.** Either no model is configured, or a daily limit has been reached (Gemini's free tier, or FinShield's own budgets such as `EXPLAIN_PER_DAY`). The app falls back to the deterministic template, and scores never change.

### 8. Local vs. live

The live site runs the API on Render and the site on Vercel, with the proxy as a Vercel function that holds the key. Locally, both run on your machine, the Vite dev server plays the proxy's part, and no hosting account is needed.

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
- **Analyst agent.** The live run ([`agent_live.md`](backend/evaluation/agent_live.md)) was re-run on the current prompt: 18 of 19 questions used the right tools. The miss (q07) was a citation-formatting error that the answer check withheld rather than showed.

The same author wrote the rules and the labelled and held-out sets, so even the held-out numbers are optimistic about real scammers.

Synthetic customers' profiles (average amount and spread, usual hours, categories, home city) are set by the generator, not learned from transaction history, so six rules (amount anomaly, micro amount, unusual hour, category mismatch, geographic anomaly, new category burst) compare against a perfect baseline from a customer's first transaction. This makes the synthetic results optimistic, especially for thin-history customers. The PaySim evaluation builds profiles from earlier transactions only, which is closer to real deployment. Learning profiles from history is planned for 2.0.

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
- **Backend env vars (Render):** `GEMINI_API_KEY`, `LLM_PROVIDER`, `LLM_MODEL`, `API_KEYS`, `DEMO_API_KEYS`, `PROXY_API_KEYS`, `DEMO_PER_MINUTE`, `DEMO_PER_DAY`, `ALLOWED_ORIGINS`, `ALLOWED_ORIGIN_REGEX`, `STORAGE`, `SQLITE_PATH`, `ASK_PER_MINUTE`, `ASK_PER_DAY`, `ASK_CHAT_PER_MINUTE`, `ASK_CHAT_ANSWERS_PER_DAY`, `ASK_CHAT_MODEL_CALLS_PER_DAY`, `EXPLAIN_PER_MINUTE`, `EXPLAIN_PER_DAY`, `CONFIRMATION_SECRET`, `SHADOW_REGISTRY`, `SENTRY_DSN`, `LOG_FORMAT`, `MEM_DEBUG`.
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
