# ClarifySQL

Ask a question about an online marketplace in plain English and get an answer from PostgreSQL. If the question can mean
several things that give different numbers, the app asks which one you meant.

> **how many active customers do we have right now?**
>
> How should active customers be defined?
> `Ordered in the last 90 days` `Account is marked active` `Ordered this calendar year`

The three answers are 914, 1,777 and 1,186. A plain text-to-SQL prompt picks one of them and doesn't mention the others.

The hard part is knowing when to ask. Asking every time is annoying, and asking the model "is this ambiguous?" mostly gets a no.
ClarifySQL gets a query for each plausible reading, runs them all, and asks when the results differ. It also asks about business terms
that a glossary marks as unclear.

## Results

Three systems answered the same 60 unseen questions with the same model (`gemini-3.5-flash-lite`), schema and glossary:

- **A** writes one query and never asks.
- **B** lets the model decide whether to ask.
- **C** is the engine in this repo.

| Right answers | A | B | C |
|---|---:|---:|---:|
| All 60 questions | 77% | 80% | **85%** |
| 25 clear questions | 100% | 100% | 100% |
| 22 ambiguous questions | 36% | 50% | **64%** |
| 13 questions the data can't answer | 100% | 92% | 92% |
| Asked when the question was ambiguous | 0% | 23% | 55% |
| Asked when it was clear | 0% | 0% | 4% |

C beats A by 8 points (95% interval +1 to +16), and by 27 on ambiguous questions (+14 to +43). Its 5-point lead over B is not
conclusive: the interval runs from -2 to +12.

This was the second attempt. In the first round C scored 72% against 66% for A, which could have been chance, and it asked about
only 8 of 22 ambiguous questions. The model was simply not reporting other readings. The engine was reworked on a separate
development set and then tested once on new questions. The two rounds use different questions, so their scores can't be compared
directly.

Full reports, with failures and raw outputs: [round 1](backend/benchmark/results/test/gemini-3.5-flash-lite/report.md),
[round 2](backend/benchmark/results/test2/gemini-3.5-flash-lite/report.md).

## Running it

You need Python 3.12 or newer, Node.js 22.12 or newer, Docker, and a free
[Gemini API key](https://aistudio.google.com/apikey).

```
git clone https://github.com/Yadanesh03/ClarifySQL_Text_to_sql.git
cd ClarifySQL_Text_to_sql
python start.py
```

The first run creates `.env` with random database passwords and stops. Put your key after `GEMINI_API_KEY=` and run
`python start.py` again. It installs the packages, starts PostgreSQL in Docker, loads the data, builds the frontend and serves
the app on http://127.0.0.1:8000. Later starts skip whatever is already done.

Ctrl+C stops the app. `docker compose stop` stops the database.

The free Gemini tier allowed 500 requests a day when this was built, and a question usually takes one to three. With a `GROQ_API_KEY` in
`.env`, the app switches to Groq when Gemini runs out. Each answer says which model wrote it.

Things to try:

- `Sales for Patel in 2025?`
- `Which listed products are running low, all warehouses put together?`
- `which shoe size do we sell the most of?` (not in the data, and it should say so)

There is a switch in the app that turns clarification off, so you can compare the same question with and without it.

## How it works

```mermaid
flowchart TD
    Q[Question] --> L["Look up names and glossary terms in the database"]
    L --> M["Model: list the readings, with SQL for each"]
    M --> D{"Did the model miss a doubt<br/>that the schema makes certain?"}
    D -- yes --> E["Model: write SQL for that reading too"]
    D -- no --> R
    E --> R["Check and run every query"]
    R --> C{"Same result?"}
    C -- yes --> A["Answer, with SQL, rows and assumptions"]
    C -- no --> K["Ask the user, with buttons"]
    K --> R
```

The model suggests readings. Python decides what to do with them, and each decision is logged with a reason. The main pieces are in
`backend/app/engine`:

| File | Job |
|---|---|
| `linking.py` | Finds names from the question in the database, so "Patel" is known to be a surname and part of a vendor name |
| `analysis.py` | The main model call: what could each part of the question mean, and what is the SQL for it |
| `doubts.py` | Raises doubts the model skipped, such as "orders in May" when the table has three dates |
| `decide.py` | Compares the results and decides whether to ask. No model involved |
| `clarify.py` | Runs the steps and handles the user's reply |

The backend is FastAPI with psycopg and sqlglot. The frontend is React with plain CSS. The data is a made-up Indian marketplace with
16 tables, 20,000 orders and 2,000 customers, generated from a fixed seed.

## Design decisions

**Compare results, not wording.** Two readings that return the same rows don't need a question. Empty results and zeros don't count
as agreement, because two wrong queries can both return nothing.

**The model can't wave away a doubt the schema proves.** Early versions asked the model to list ambiguities, and on 11 of 15
development questions it left the list empty. Now it has to fill in a fixed checklist, and it must quote the words that settle each
point. The code checks that those words are really in the question.

**Business terms live in a file.** `glossary.yaml` says what "revenue" or "active customer" can mean, and whether to ask or assume a
default. "Last quarter" is set to assume the calendar quarter, so the app states that assumption and moves on.

**Generated SQL is untrusted.** It is parsed, checked against a list of allowed functions and tables, and rebuilt from the parse tree
before it runs. It then runs as a database role that can only read the shop tables, with a 5-second limit.

**"Today" is fixed.** The data ends on 30 June 2026 and every relative date is measured from there, so results are repeatable.

**No silent model changes in the benchmark.** The Groq fallback is for the live app only. If the quota runs out during a benchmark, it
saves and resumes later.

## Limitations

- C still misses a lot. It asked about 12 of the 22 ambiguous questions in round 2. "5 biggest customer orders" went straight to money
  without checking whether units were meant.
- The model varies between runs. "Orders" from a vendor called Gupta were counted once as customer orders and once as purchase orders
  sent to that vendor, so check the SQL shown under an answer that matters.
- 60 questions is a small test, and it was one model, one schema and one run.
- The questions and reference SQL were generated with an LLM. A second, independent set of SQL gave the same results, but no person has
  reviewed them. The user who answers the clarifying questions in the benchmark is simulated by an LLM as well.
- A gives a single answer, so it can score at most 50% on ambiguous questions. Read that gain next to the clear questions.
- Every ambiguous test question has exactly two meanings that count equally. Real questions are messier.
- It runs on your own machine. There is no login and it isn't set up for deployment.
- Google may use prompts sent on the free tier, so don't point it at real customer data without checking the terms.

## Development

Run these from `backend/`, with the database running. On macOS and Linux, use `.venv/bin/python`.

```
.venv\Scripts\python -m pytest -q                 tests; the model is always mocked
.venv\Scripts\python -m app.chat -v               chat in the terminal and see each decision
.venv\Scripts\python -m app.db.seed               rebuild the shop data
.venv\Scripts\python -m benchmark.run_dev -v      run the development questions
.venv\Scripts\python -m benchmark.run --dry-run   estimate the cost of a benchmark run
```

For frontend work, keep the app running and use `npm run dev` in `frontend/`, which serves http://127.0.0.1:5173.

Model names, rate limits and the size of the data are in `config.toml`.
