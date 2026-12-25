# Text-to-SQL assistant with a clarification engine

Plain-English questions about a synthetic Indian e-commerce marketplace become PostgreSQL, run, and
come back as an English answer. Ambiguous questions get a short clarifying question instead of a guess.
**The clarification engine and the benchmark are the point**; they outrank UI polish and extra features.

The full specification is `text-to-sql-Project-Plan.md`. Read the relevant section before each phase.

## Status

- Phases 1 (database), 2 (benchmark dataset), 3 (Gemini client, SQL safety, system A), 4 (clarification engine,
  systems B and C, simulated user, conversation store), 5 (API, frontend, Groq fallback) and 6 (benchmark) are done. The first benchmark showed no clear gain for
  C, so the user asked to improve C; round 2 on `test2` is done and published. Phase 7 (README, `start.py`,
  check from a clean copy) is done too, so all phases are complete.
- Test splits are used once. `test` was run on 25 December 2026 (round 1) and `test2` on 26 December 2026 (round 2, commit
  `890c4e3`). Both results stay as published. No unseen test split is left: after a change to the engine, new scores need new questions.
- **Never tune the engine, prompts or glossary on a test split**, not even on a used one. Use dev only.
- The user's `.env` names the Groq key `GROQ_API` and holds three Gemini keys. Only `Gemini_API_3` is used, as the user
  decided on 26 December 2026 for benchmark round 2 (`Gemini_API_2` ran round 1, and both older keys were used for dev tuning). `GEMINI_API_KEY`, if set, comes first. Never
  switch keys automatically or on your own initiative. Calls are counted per key.

## Rules

- Work one phase at a time, in order. Never start work from a later phase early.
- End of phase: run its checks, show what was built, the results, how to try it, and a suggested commit
  message. Then ask "Continue to Phase N?" and wait. "continue" means go ahead with sensible, stated defaults.
- **Never run `git commit`, `git push` or anything that changes history or branches.** The user commits.
  Read-only git commands are fine.
- No placeholders, TODOs or stubbed features. Fix what is broken before asking to continue.
- Never invent a benchmark number. Until the benchmark has run, the README says "not run yet".
- If a requirement is a bad idea, say why before changing it.
- After the test split is frozen, do not open it while building or tuning the engine, and do not change
  prompts or the glossary because of it. Use only the dev split.
- Do not describe the dataset as human-written or human-reviewed unless the user says so.
- LLM: one Gemini key, one project, no key rotation. Unit tests always mock the LLM; dev runs always use
  the disk cache. Never switch models silently or mix models within a benchmark run.
- Free-tier prompts may be used by Google, so the database holds synthetic data only.
- LLM-written SQL is untrusted: safety is enforced in code, never by the prompt.
- Never use `now()` or `CURRENT_DATE` for business logic. The fixed "today" is in `config.toml`.
- Never print or commit `.env`.

## Stack

- Backend: Python, FastAPI, psycopg 3, sqlglot, pydantic, pytest
- Database: PostgreSQL 17 in Docker Compose (localhost only, 1 GB limit), `pg_trgm`
- LLM: Gemini API via `google-genai`; optional Groq fallback for the live app only
- Frontend: React + Vite, plain JavaScript, plain CSS. No TypeScript, no UI library
- No local LLMs, local embeddings or vector database

Dependencies are added in the phase that first needs them.

## Layout

```
README.md                 for people who visit the project: plain, specific wording; every number comes from a report
start.py                  sets up what is missing and starts everything (standard library only)
config.toml               fixed "today", seed and data scale (committed, no secrets)
.env / .env.example       connection strings and API keys
docker-compose.yml        PostgreSQL only
backend/app/config.py     loads config.toml and .env
backend/app/db/schema.sql tables, constraints and the comments used as LLM schema context
backend/app/db/generate.py  deterministic data generator (pure Python, no database)
backend/app/db/seed.py    rebuilds the `shop` schema, loads data, creates the read-only role
backend/app/glossary.yaml business terms, their meanings, defaults and ask/assume policy
backend/app/context.py    schema, glossary and "today" as prompt text, shared by every system
backend/app/llm/          client.py (cache, retries, JSON checks), store.py (SQLite cache and rate limits),
                          gemini.py and groq.py (the only code that calls the APIs), check.py (reliability check),
                          fallback.py (live app only: Groq takes over when Gemini cannot answer)
backend/app/sql/          validate.py (allow-list check of LLM SQL), execute.py (runs it read-only)
backend/app/db/app_schema.py  creates the `app` schema (conversations) and its own role
backend/app/engine/       the assistant, independent of the API layer:
    linking.py            step 1: database values and glossary terms found in the question (no LLM)
    analysis.py           step 2: the one LLM call that proposes readings with SQL; checks its quotes
    doubts.py             follows up what step 2 left open: doubts that the schema makes certain and doubts the LLM
                          mentions; a second LLM call writes their queries (only if there are doubts)
    decide.py             steps 3 and 4: compares results and decides whether to ask (pure Python)
    clarify.py            system C: ties the steps together; state goes in and out as plain data
    llm_only.py           system B (benchmark only); direct.py is system A
    compare.py            result-set comparison, used by the engine and for scoring
    session.py            stores conversations, clarifications and logged decisions in PostgreSQL
    answer.py, types.py   English answer from the rows; types shared by everything above
backend/app/api.py        FastAPI endpoints, a thin layer over session.py; serve.py starts it on 127.0.0.1
backend/app/benchmark_results.py  format of results.json: the benchmark writes it, the benchmark page shows it
backend/app/ask.py        one question without clarification; backend/app/chat.py: chat with clarification
backend/benchmark/data/   dev.json, test.json, test2.json, review sheets (generated CSV), *.sha256 (freeze locks)
backend/benchmark/dataset.py  question format, loader and freeze lock
backend/benchmark/check_dataset.py  runs every gold query and writes the review sheets
backend/benchmark/systems.py  runs one question through A, B or C; simulated_user.py answers clarifications
backend/benchmark/run.py   the benchmark: runs, resumes and publishes; records.py is what it saves per question,
                          metrics.py the numbers, report.py the Markdown report and the limitations
backend/benchmark/results/<split>/<model>/  records.jsonl (raw outputs), run.json, results.json, report.md (committed)
backend/benchmark/run_dev.py  runs and scores the systems on the dev split; --dry-run estimates the test run
frontend/src/             React app: Chat.jsx holds the state, Turn, Clarification, Answer and Benchmark show it
backend/tests/            pytest; database tests need a seeded database; llm_fakes.py is the mocked LLM
.cache/llm.sqlite         LLM reply cache and request log (not committed; deleting it loses the daily count)
```

## Commands

From the project root:

```
python start.py                          set up what is missing and start the app on http://127.0.0.1:8000
docker compose up -d --wait
```

From `backend/` (Windows; the virtual environment is `backend/.venv`):

```
.venv\Scripts\python -m app.db.seed      rebuild and reseed; prints row counts and checksums
.venv\Scripts\python -m benchmark.check_dataset dev  check gold SQL and rewrite the review sheet
.venv\Scripts\python -m pytest -q        run the tests
.venv\Scripts\python -m app.db.app_schema  create or update the conversation store (keeps its data)
.venv\Scripts\python -m app.serve            start the API on http://127.0.0.1:8000 (also serves frontend/dist)
.venv\Scripts\python -m app.chat -v         chat with the clarification engine and see its decisions
.venv\Scripts\python -m app.ask "..." -v  ask one question (system A)
.venv\Scripts\python -m app.llm.check     check the models and send 5 live prompts (--list-only sends none)
.venv\Scripts\python -m benchmark.run_dev --systems A,B,C -v  run the dev split, from the cache where possible (--only dev-001 for some)
.venv\Scripts\python -m benchmark.run --dry-run  estimate calls, tokens and time of the test run
.venv\Scripts\python -m benchmark.run        run or resume the benchmark on the newest test split (needs a clean git tree)
.venv\Scripts\python -m benchmark.run --split dev  rehearse it on the dev split; writes to .cache
```

From `frontend/`:

```
npm install                              once
npm run dev                              http://127.0.0.1:5173, forwards /api to the API on port 8000
npm run build                            writes frontend/dist, which the API then serves itself
```

## Data conventions

- Business tables live in the `shop` schema. All dates are plain `date` values; money is `numeric` INR.
- Shipped and delivered dates are stored once, in `shipments` (exactly one per dispatched order).
- `order_items (vendor_id, product_id)` has a foreign key to `vendor_products`, so a line can only
  name a vendor that really supplies the product.
- Every table and column needs a `COMMENT`; a test enforces it.

## LLM and SQL conventions

- All LLM calls go through `LlmClient.generate`. It raises `LlmUnavailable` for API failures (never a wrong
  answer) and `InvalidReply` after one JSON retry (counts as wrong).
- All LLM-written SQL goes through `run_query`. It runs the SQL regenerated from the checked tree. A new SQL
  function must be added to `ALLOWED_FUNCTIONS` in `validate.py`, with a test.
- Gemini 3.5 and later ignore `temperature`; `thinking_level` in `config.toml` is the setting that matters.
- Changing the prompt, glossary, schema comments or model settings changes the cache key, so a dev run costs quota.

## Clarification engine conventions

- The LLM only proposes readings. Whether to ask is decided in `decide.py`, and every decision has a logged reason
  (`app.decisions`; `-v` on the command line).
- A glossary term with policy `ask` forces a question only if the query reads one of its `tables`, no valid quote
  resolves it and the readings do not cover it. Terms with policy `assume` never cause a question.
- The model must fill in every one of the `Checks`: lists that could stay empty were left empty. What it claims to be settled is
  checked against the words of the question. Doubts from the schema (`certain`) cannot be dismissed by the LLM;
  the LLM's own doubts are followed up only if nothing else is open.
- A name that step 1 found only as a part of stored names is matched as a part (`match_parts_of_names`), without an LLM call.
- `AMBIGUITY_TYPES`, `HOW_TO_CHECK` and `Checks` in `analysis.py` are shared by B and C, so that B is a fair baseline: only the
  deterministic checks, the follow-up call and the result comparison are missing from it. Tune both on dev, never only C. All systems share `business_context()`.
- The `app` role cannot read `shop`, and the read-only role cannot read `app`.

## Live app conventions

- The live app uses `create_live_client()` (Gemini with Groq as fallback); the benchmark and the command-line tools
  use `create_client()`, which never switches models. Each answer names the models that wrote it.
- API errors are JSON with `code` and a `message` that can be shown to the user as it is.
- In the frontend, marigold is used only where the app asks the user something.

## Benchmark run

- `prompt_version` is a hash of everything that can change an answer (`DECISIVE` in `run.py`). A run refuses to resume
  after such a change. Metrics and report code may change: running again only rewrites the published files.
- Nothing is published while a question is pending. API failures stay pending; invalid JSON and failed SQL are wrong.

## Benchmark dataset

- Questions were written by one subagent that never saw the glossary or engine design. A second one wrote
  independent SQL from question + intent + schema only, and all results agree with the gold SQL.
- Dev has 54 questions: 15 from Phase 2 and 39 from the pool of 107 written for round 2. Subagents wrote that pool, its gold SQL
  and the independent SQL (no disagreements, 8 questions rejected). A seeded random draw split it into `test2` and dev, so both are
  equally hard.
- Capital letters in results are ignored when scoring since round 2 (this changes no score of round 1).
- Gold results hold only the columns the question asks for. Customers are identified by customer ID.
- `ordered` is true only when the question explicitly asks for a ranking or sort, not merely for "top 5".
- `glossary_covered` is true when one glossary term lists both meanings, even if its phrases do not match.
- If the seed data changes, rerun `check_dataset`: gold answers, ties and meaning differences may change.
