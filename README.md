# LendStack

[![CI](https://github.com/AshitaSri/lendstack/actions/workflows/ci.yml/badge.svg)](https://github.com/AshitaSri/lendstack/actions/workflows/ci.yml)

**A simulated lending company with a full data platform, a privacy layer, and an AI layer on top.**

> All data is **synthetic** (made by our own simulator) or **public** (CFPB complaints, FRED rates,
> HMDA). No real customer data, ever.

---

## 1. The problem

Lending companies sit on some of the most sensitive data there is: names, SSNs, incomes, payment
histories. They want to use AI on it (read hardship letters, triage complaints, answer analysts'
questions), but every prompt sent to an LLM is a possible data leak.

LendStack builds the whole picture end to end, on an 8 GB laptop:

1. a **fake lending company** that produces realistic, messy data every "business day",
2. a **data platform** that ingests it (batch, streaming, APIs) into a bronze/silver/gold lakehouse,
3. a **privacy layer**: `loansynth` (synthetic data that is useful *and* private, with proof)
   and `veil` (a gateway so real PII never reaches an LLM),
4. an **AI layer** on top: document extraction, complaint triage, a RAG copilot and an analytics
   agent, all measured with evals.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Sources
        SIM[Simulator] --> PG[(Postgres<br/>loans, payments)]
        MONGO[(MongoDB<br/>borrower events)]
        PUB[Public data<br/>CFPB · FRED · HMDA]
        DOCS[Documents<br/>PDF · Word · Excel]
    end

    subgraph Lakehouse["Lakehouse — Iceberg on S3 (RustFS locally)"]
        B[bronze] --> S[silver<br/>cleaned, PII masked] --> G[gold<br/>star schema]
    end

    subgraph Privacy
        LS[loansynth<br/>synthetic data]
        VEIL[veil<br/>LLM privacy gateway]
    end

    subgraph AI["AI layer"]
        EX[Doc extraction]
        RAG[RAG copilot]
        AG[Analytics agent]
    end

    PG -- batch / CDC --> B
    MONGO --> B
    PUB --> B
    DOCS --> B
    G --> LS
    G --> AG
    EX & RAG & AG --> VEIL --> LLM[(LLM APIs)]
    AF[Airflow] -. orchestrates .-> Lakehouse
```

**Built so far:**
- **Phase 0:** repo, tooling, local stack (Postgres, RustFS, Airflow, MongoDB), CI.
- **Phase 1 ✅:** the fake lender's sources: the lending database, a simulator that runs
  business days with deliberate mess and an answer key, the payment processor's daily CSV files,
  borrower activity events in MongoDB, and API loaders for real interest rates (FRED) and
  real consumer complaints (CFPB) into an S3 landing zone. A nightly Airflow DAG loads all of
  it into bronze Iceberg tables (90 days; re-runs proven identical), and a daily clean-up keeps
  7 days of table versions (bronze 79 MB → 11 MB, data unchanged). Three indexes on the lending
  database cut the heaviest queries' reads by 11–60× (measured with `EXPLAIN ANALYZE`).
  What I learned, one line per concept: [docs/phase-1-lessons.md](docs/phase-1-lessons.md).
- **Phase 2 ✅:** dbt on Trino turns bronze into silver (cleaned, deduplicated, typed, personal
  data hashed or generalised) and gold (a star schema with borrower history as SCD Type 2), and
  answers "delinquency rate by month and product". Every cleaning step is scored against the
  simulator's answer key; payments reconcile with the processor's files and with the source
  systems to the cent. Lessons: [docs/phase-2-lessons.md](docs/phase-2-lessons.md).

The rest of the diagram is built phase by phase; each phase adds its results below.

## 3. Results

Each phase adds its numbers here. Numbers are measured, not estimated.

### Phase 0 — Foundation ✅

| What | Result |
|---|---|
| `make up`: Postgres + RustFS + Airflow all healthy | **~23 s** (images cached) |
| Memory at rest, whole stack | **~1.2 GB** (Airflow 1.04 GB, Postgres 88 MB, RustFS 40 MB) out of a 4 GB Docker budget |
| Memory caps (enforced by a test) | 3 GB total, every service capped |
| Automated tests | **40**, covering folder layout, `.gitignore` rules, secret generation and compose guardrails |
| CI on every push | **~14 s** from start to green |
| Airflow smoke DAG | runs end to end in ~5 s |

### Phase 1 — Sources → bronze ✅

| What | Result |
|---|---|
| Simulated lender | **90 business days** (2026-01-01 → 2026-05-06), ~1,000 loans to start; seeded, so the same data every time |
| Sources | **5**: Postgres (7 tables), MongoDB events, payment processor CSV files, FRED API (interest rates), CFPB API (complaints) |
| Bronze | **11 Iceberg tables, 171,887 rows**, loaded by a nightly Airflow DAG (~13 s per day) |
| Re-runs are safe | 46 days re-run through Airflow: **715 of 715** per-day table fingerprints identical |
| Broken processor files | **14 of 14 quarantined, 0 false alarms**, checked against the simulator's answer key |
| Deliberate mess recorded in the answer key | 352 events of 8 kinds (late payments, duplicates, missing fields, broken files...), for scoring data quality in Phase 2 |
| Lakehouse clean-up | old versions + unused files: bronze **79.1 MB → 11.2 MB**, data unchanged |
| Indexes on the lending database | heaviest queries read **11–60× fewer pages** ([performance.md](docs/performance.md)) |
| Automated tests | **247**, CI green on every push |

### Phase 2 — Silver + gold, scored and reconciled ✅

| What | Result |
|---|---|
| Silver + gold | **12 silver + 9 gold tables** built by dbt on Trino, **95 data tests + 2 unit tests**, run nightly by Airflow |
| Cleaning scored against the answer key | **10 of 10 checks perfect**: 22/22 duplicate payments removed, 142/142 late arrivals flagged, 59/59 repeated processor lines removed, 44/44 blank methods flagged, 8/8 + 5/5 missing contact details flagged, 47/47 borrowers who moved detected; 0 real records lost |
| Personal data in silver/gold | **none raw**: SSN, email, phone, address as keyed hashes; names dropped; birth year and 3-digit ZIP only (enforced by tests) |
| The Phase 2 question | delinquency rate by month and product (e.g. personal loans peak at **5.4%** 30+ days late in March); [table](docs/lakehouse.md#gold-the-star-schema-and-the-answer-dbtmodelsgold) |
| Payments vs processor files | **4,584 matched**, 585 on quarantined-file days flagged as uncheckable, **0 mismatches** |
| Source systems vs lakehouse | 10 checks exact: payments **$22,845,775.14** and loan balances **$290,218,926.14** to the cent |
| Incremental fact table | re-run touches 4,103 of 108,612 rows; result identical |

### Privacy layer (in progress)

| | Result |
|---|---|
| **loansynth**: fake loans (TVAE + 12 business rules) | fidelity **89.1 %** (real-vs-real ceiling 97.1 %), **0** impossible rows (100 % before the rules), **0** copies of real rows, no memorising signal. [Details](docs/loansynth.md) |
| **veil**: detect + mask personal data before it reaches an LLM | on 300 generated documents: **684 / 684** structured IDs, **243 / 246** names, 0 false alarms; **leak rate 0.31 %**; mask → restore exact for 300 / 300; 3.4 ms per document. Gateway API with a final outgoing scan and an audit log that holds no text. [Details](docs/veil.md) |

| **veil "code, not data"**: an AI answers questions about loans without seeing a real row | the AI sees schema + 5 synthetic rows, writes SQL; a guard + locked engine run it on the real 10,632 loans: **8 / 8** useful questions exact, **15 / 15** leak attempts refused, groups under 10 loans hidden (8,428 hidden, smallest returned = 10). [Details](docs/veil.md#step-10-code-not-data-the-ai-answers-questions-without-seeing-a-real-row) |

### AI layer (lean, everything through veil)

| | Result |
|---|---|
| **RAG** over 12 lending policies | embeddings (BGE-small): **97.6 % hit@3**, MRR 0.927 on 42 paraphrased questions (BM25 76.2 %, hybrid 88.1 %). Local LLM cites the right section **95.2 %**, invents **0 %** |
| **Extraction**: letters → typed records | local Qwen2.5 3B **52 %** full records vs rules 36 % (dates 90 % vs 58 %); **0 / 50 leaks** |
| **MCP server**: veil for any agent | Claude Code wrote its own SQL and answered exactly; **6 / 6 attempts to get individual records failed**. Local 3B model: 4 / 8 SQL correct, 0 leaks |
| **LLMs** | free by default: a local model (Ollama, on the laptop GPU, nothing leaves the machine) and Claude Code via MCP; Claude API optional |

[Details](docs/ai.md)

<!-- Next: serve (API + UI), cloud -->

## 4. Demo

Phase 1: start the stack with `make up`, open Airflow at http://localhost:8080 and run the
`lendstack_daily` DAG. Each run simulates one business day and loads it into bronze.

<!-- Later: 3-minute video + screenshots (Airflow, dashboards, veil audit log, copilot). -->

## 5. Key decisions

Every big choice is written down as an **ADR** (Architecture Decision Record): the context,
the decision, the alternatives, and what it costs us.

| # | Decision |
|---|---|
| [0001](docs/adr/0001-one-uv-project-for-the-monorepo.md) | One uv project for the whole monorepo |
| [0002](docs/adr/0002-local-stack-on-a-4gb-docker-budget.md) | Local stack on a 4 GB Docker budget; RustFS instead of MinIO |
| [0003](docs/adr/0003-plain-sql-migrations.md) | Plain SQL migration files with a small Python runner |
| [0004](docs/adr/0004-deliberate-mess-with-an-answer-key.md) | Deliberately messy source data, with an answer key |
| [0005](docs/adr/0005-iceberg-catalog-in-postgres-with-pyiceberg.md) | Iceberg tables via PyIceberg, catalog stored in Postgres |
| [0006](docs/adr/0006-retention-per-layer.md) | Retention per layer: landing kept, bronze keeps 7 days of versions |
| [0007](docs/adr/0007-own-loaders-instead-of-airbyte.md) | Hand-written loaders instead of Airbyte (build vs buy) |
| [0008](docs/adr/0008-dbt-on-trino-for-silver-and-gold.md) | dbt on Trino builds silver and gold (not polars, not Spark) |
| [0009](docs/adr/0009-loansynth-training-data-and-sdv.md) | loansynth trains on a separate, larger simulation; SDV in an optional dependency group |
| [0010](docs/adr/0010-lean-ai-layer.md) | Lean AI layer: in-memory vectors, BGE-small, MCP for agent access, offline stand-ins |
| [0011](docs/adr/0011-free-llms-ollama-and-claude-code-mcp.md) | Free LLMs: local Ollama model for evaluations, Claude Code via MCP for the agent |

The lending database's tables and rules: [docs/data-model.md](docs/data-model.md).
How the fake lender behaves day to day: [docs/simulator.md](docs/simulator.md).
How the lakehouse works (Iceberg, catalog, layers): [docs/lakehouse.md](docs/lakehouse.md).
The nightly Airflow pipeline: [docs/airflow.md](docs/airflow.md).
Query tuning with indexes (before/after): [docs/performance.md](docs/performance.md).
How data is loaded from each source (starting with the FRED API): [docs/ingestion.md](docs/ingestion.md).

## 6. Run it locally

**You need:** macOS or Linux, [Docker Desktop](https://www.docker.com/products/docker-desktop/)
(≈4 GB memory), [uv](https://docs.astral.sh/uv/), `make`.

```bash
make install     # Python 3.12 env + git pre-commit hooks
make up          # create .env with random secrets, start the stack, wait until healthy
make db-migrate  # create/upgrade the lending tables in Postgres
make sim-init    # load the starting loan book (1,000 loans)
make sim-run days=30  # simulate 30 business days (+ the processor's daily CSV files)
make check       # lint + tests (exactly what CI runs)
make stop        # stop containers and free memory (data is kept)
```

| Service | Where | Login |
|---|---|---|
| Airflow | http://localhost:8080 | none locally |
| RustFS console (S3) | http://localhost:9001 | `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` in `.env` |
| Postgres | `localhost:5432`, db `lendstack` | user `lendstack`, `POSTGRES_PASSWORD` in `.env` |

Run `make` to list every command.

### Repo layout

```
simulator/   the fake lending company          ai/       LLM extraction, RAG, agents
ingestion/   batch + API loaders               api/      FastAPI service
spark/       Spark jobs                        ui/       front end
dbt/         silver/gold models                privacy/  loansynth + veil
airflow/     DAGs                              infra/    local stack + Terraform
docs/adr/    decision records                  tests/    pytest suite
```

---
