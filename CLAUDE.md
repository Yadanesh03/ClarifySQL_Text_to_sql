# Text-to-SQL assistant with a clarification engine

Plain-English questions about a synthetic Indian e-commerce marketplace become PostgreSQL, run, and
come back as an English answer. Ambiguous questions get a short clarifying question instead of a guess.
**The clarification engine and the benchmark are the point**; they outrank UI polish and extra features.

The full specification is `text-to-sql-Project-Plan.md`. Read the relevant section before each phase.

## Status

- Phase 1 (database) and Phase 2 (benchmark dataset) are done. Next: Phase 3.
- The test split is frozen. **Do not open `test.json` or `review_test.csv`** before the Phase 6 run, and do not
  print their contents from scripts or tests.
- The Gemini key in the user's `.env` is named `Gemini_API`; accept that name as well as `GEMINI_API_KEY`.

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
config.toml               fixed "today", seed and data scale (committed, no secrets)
.env / .env.example       connection strings and API keys
docker-compose.yml        PostgreSQL only
backend/app/config.py     loads config.toml and .env
backend/app/db/schema.sql tables, constraints and the comments used as LLM schema context
backend/app/db/generate.py  deterministic data generator (pure Python, no database)
backend/app/db/seed.py    rebuilds the `shop` schema, loads data, creates the read-only role
backend/app/glossary.yaml business terms, their meanings, defaults and ask/assume policy
backend/benchmark/data/   dev.json, test.json, review sheets (generated CSV), test.sha256 (freeze lock)
backend/benchmark/dataset.py  question format, loader and freeze lock
backend/benchmark/compare.py  result-set comparison used for scoring
backend/benchmark/check_dataset.py  runs every gold query and writes the review sheets
backend/tests/            pytest; database tests need a seeded database
```

## Commands

From the project root:

```
docker compose up -d --wait
```

From `backend/` (Windows; the virtual environment is `backend/.venv`):

```
.venv\Scripts\python -m app.db.seed      rebuild and reseed; prints row counts and checksums
.venv\Scripts\python -m benchmark.check_dataset dev  check gold SQL and rewrite the review sheet
.venv\Scripts\python -m pytest -q        run the tests
```

## Data conventions

- Business tables live in the `shop` schema. All dates are plain `date` values; money is `numeric` INR.
- Shipped and delivered dates are stored once, in `shipments` (exactly one per dispatched order).
- `order_items (vendor_id, product_id)` has a foreign key to `vendor_products`, so a line can only
  name a vendor that really supplies the product.
- Every table and column needs a `COMMENT`; a test enforces it.

## Benchmark dataset

- Questions were written by one subagent that never saw the glossary or engine design. A second one wrote
  independent SQL from question + intent + schema only, and all results agree with the gold SQL.
- Gold results hold only the columns the question asks for. Customers are identified by customer ID.
- `ordered` is true only when the question explicitly asks for a ranking or sort, not merely for "top 5".
- `glossary_covered` is true when one glossary term lists both meanings, even if its phrases do not match.
- If the seed data changes, rerun `check_dataset`: gold answers, ties and meaning differences may change.
