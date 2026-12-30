# LendStack developer commands. Run `make` or `make help` to list them.
.DEFAULT_GOAL := help

# Load .env into Python commands when it exists (CI has no .env and sets variables itself).
ENV_FILE := $(if $(wildcard .env),--env-file .env,)
.PHONY: help install lint format test check clean env up stop down ps logs reset db-migrate db-shell sim-init sim-reset sim-run ingest-fred ingest-cfpb

help: ## Show this list of commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install: ## Install Python deps and the git pre-commit hooks
	uv sync
	uv run pre-commit install

lint: ## Check code style without changing anything
	uv run ruff check .
	uv run ruff format --check .

format: ## Auto-fix style issues
	uv run ruff check --fix .
	uv run ruff format .

test: ## Run the test suite (database tests need `make up s=postgres`)
	uv run $(ENV_FILE) pytest

check: lint test ## Lint + tests (exactly what CI runs)

clean: ## Remove tool caches
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

# ---------- Local stack (Docker Compose) ----------
# Optional: pick services with s=..., e.g. `make up s=postgres` or `make logs s=airflow`.

env: ## Create .env with random secrets, or add new settings (never changes existing ones)
	uv run python infra/local/create_env.py

.env: env

up: env ## Start the stack (or s=...) and wait until healthy
	docker compose up -d --wait --wait-timeout 300 $(s)
	@echo ""
	@echo "  Airflow UI      http://localhost:8080"
	@echo "  RustFS console  http://localhost:9001  (RUSTFS_ACCESS_KEY / RUSTFS_SECRET_KEY in .env)"
	@echo "  Postgres        localhost:5432  db=lendstack user=lendstack (password in .env)"

stop: ## Stop containers, keep them and their data (frees RAM)
	docker compose stop $(s)

down: ## Remove containers, keep data volumes
	docker compose down

ps: ## Show each service's status and health
	docker compose ps

logs: ## Follow logs (one service: make logs s=airflow)
	docker compose logs -f --tail=100 $(s)

reset: ## DANGER: remove containers AND delete all local data volumes
	docker compose down --volumes

# ---------- Lending database ----------

db-migrate: .env ## Create/upgrade the lending tables in Postgres
	uv run $(ENV_FILE) python -m simulator.migrate

DBT_DIRS := --project-dir dbt --profiles-dir dbt

dbt-debug: env ## Check that dbt can reach Trino (needs postgres + rustfs + trino)
	uv run $(ENV_FILE) dbt debug $(DBT_DIRS)

dbt-build: env ## Build and test silver + gold with dbt (s=<selector> for a subset, e.g. s=silver)
	uv run $(ENV_FILE) dbt build $(DBT_DIRS) $(if $(s),--select $(s),)

dbt-parse: ## Check every dbt model and YAML file parses (no database needed; runs in CI)
	uv run $(ENV_FILE) dbt parse $(DBT_DIRS)

silver-score: env ## Score silver against the simulator's answer key (needs postgres + trino, silver built)
	uv run $(ENV_FILE) python -m simulator.answer_key

reconcile: env ## Compare source systems with the lakehouse: rows and money (needs postgres, mongo, trino)
	uv run $(ENV_FILE) python -m ingestion.reconcile

db-tune: env ## Measure the 3 heaviest queries without vs with their indexes (needs postgres)
	uv run $(ENV_FILE) python -m simulator.query_tuning

db-shell: ## Open a SQL prompt on the lending database
	docker compose exec postgres psql -U lendstack -d lendstack

# ---------- Simulator ----------

sim-init: db-migrate ## Load the starting loan book (1,000 existing loans) into an empty database
	uv run $(ENV_FILE) python -m simulator.loan_book

sim-reset: db-migrate ## DANGER: delete all simulated data and files, then load the starting book again
	rm -rf data/processor
	uv run $(ENV_FILE) python -m simulator.events --reset
	uv run $(ENV_FILE) python -m simulator.loan_book --reset

sim-run: db-migrate ## Simulate business days (needs postgres + mongo; e.g. days=30, clean=1)
	uv run $(ENV_FILE) python -m simulator.business_day --days $(or $(days),1) $(if $(clean),--clean,)

TRAINING_DB := lendstack_training

training-data: env ## Bigger, separate simulation to train loansynth on (e.g. loans=10000 days=120); main database untouched
	@docker compose exec -T postgres psql -U lendstack -d lendstack -tAc \
		"select 1 from pg_database where datname = '$(TRAINING_DB)'" | grep -q 1 \
		|| docker compose exec -T postgres createdb -U lendstack $(TRAINING_DB)
	POSTGRES_DB=$(TRAINING_DB) uv run $(ENV_FILE) python -m simulator.migrate
	POSTGRES_DB=$(TRAINING_DB) uv run $(ENV_FILE) python -m simulator.loan_book --reset --loans $(or $(loans),10000)
	POSTGRES_DB=$(TRAINING_DB) uv run $(ENV_FILE) python -m simulator.business_day \
		--days $(or $(days),120) --clean --postgres-only

# ---------- Privacy layer ----------

loansynth-baseline: env ## loansynth step 1: fake loans (Gaussian copula) + fidelity and rule report (needs postgres + training-data)
	uv run --group privacy $(ENV_FILE) python -m privacy.loansynth.baseline

loansynth-compare: ## loansynth step 2: Gaussian copula vs CTGAN vs TVAE (CPU, ~4 min; e.g. epochs=50)
	uv run --group privacy python -m privacy.loansynth.compare $(if $(epochs),--epochs $(epochs),)

loansynth-rules: ## loansynth step 3: retrain with the 12 business rules, count what each layer fixes (~4 min)
	uv run --group privacy python -m privacy.loansynth.enforce $(if $(epochs),--epochs $(epochs),)

loansynth-privacy: ## loansynth step 4: exact copies + distance-to-closest-record check on the rule-enforced tables
	uv run --group privacy python -m privacy.loansynth.privacy_check

veil-eval: ## veil: score personal-data detection on the 300-document test set (names=0: patterns only)
	$(if $(filter 0,$(names)),uv run python -m privacy.veil.evaluate,uv run --group privacy python -m privacy.veil.evaluate --with-names)

veil-api: ## veil gateway API on http://localhost:8090/docs (Claude if ANTHROPIC_API_KEY is set, else a local stand-in)
	uv run --group privacy $(ENV_FILE) uvicorn privacy.veil.api:app --host 127.0.0.1 --port 8090

veil-sql-eval: ## veil code-not-data: useful exact, leaks refused, small groups hidden (llm=1: the LLM writes the SQL)
	uv run --group privacy $(ENV_FILE) python -m privacy.veil.sql_eval $(if $(llm),--llm,)

veil-ask: ## veil code-not-data: ask a question; Claude writes SQL from schema + fake rows (needs ANTHROPIC_API_KEY; q="...")
	uv run --group privacy $(ENV_FILE) python -m privacy.veil.code_not_data "$(q)"

# ---------- AI layer ----------

AI_GROUPS := --group privacy --group ai
# Ollama: on PATH, or the GitHub release unpacked in ~/.local/ollama (see docs/ai.md)
OLLAMA ?= $(shell command -v ollama || echo $(HOME)/.local/ollama/ollama)
OLLAMA_MODEL ?= qwen2.5:3b

llm-up: ## Start the free local LLM (Ollama, ~2.5 GB RAM: stop Docker first) and download the model once
	@curl -s 127.0.0.1:11434/api/version >/dev/null || (nohup $(OLLAMA) serve > $(HOME)/.ollama-serve.log 2>&1 &)
	@for i in 1 2 3 4 5 6 7 8 9 10; do curl -s 127.0.0.1:11434/api/version >/dev/null && break; sleep 1; done
	$(OLLAMA) pull $(OLLAMA_MODEL)

llm-down: ## Stop the local LLM and free its memory
	-pkill -f "ollama serve"


rag-eval: ## RAG: score BM25 vs embeddings vs hybrid on 42 labelled policy questions
	uv run $(AI_GROUPS) $(ENV_FILE) python -m ai.rag.evaluate $(if $(answers),--answers,)

rag-ask: ## RAG: answer a policy question through veil (Claude if ANTHROPIC_API_KEY, else extractive; q="...")
	uv run $(AI_GROUPS) $(ENV_FILE) python -m ai.rag.answer "$(q)"

extract-eval: ## Extraction: 50 letters -> typed records through veil (rules baseline; Claude if ANTHROPIC_API_KEY)
	uv run $(AI_GROUPS) $(ENV_FILE) python -m ai.extract.evaluate

mcp: ## veil MCP server on stdio: agents query loans without seeing rows (claude mcp add veil -- make -C <repo> -s mcp)
	@uv run --quiet $(AI_GROUPS) python -m ai.mcp_server

# ---------- Ingestion ----------

ingest-fred: env ## Download FRED interest rates into the landing zone (needs rustfs + FRED_API_KEY)
	uv run $(ENV_FILE) python -m ingestion.fred

ingest-cfpb: env ## Download CFPB loan complaints into the landing zone (needs rustfs)
	uv run $(ENV_FILE) python -m ingestion.cfpb

hello-iceberg: env ## Demo: create a tiny Iceberg table, write twice, time travel (needs postgres + rustfs)
	uv run $(ENV_FILE) python -m ingestion.hello_iceberg

bronze-postgres: env ## Load one day of every lending table into bronze (e.g. make bronze-postgres day=2026-01-05)
	uv run $(ENV_FILE) python -m ingestion.bronze_postgres $(day)

bronze-mongo: env ## Load one day of borrower events from MongoDB into bronze (e.g. make bronze-mongo day=2026-01-05)
	uv run $(ENV_FILE) python -m ingestion.bronze_mongo $(day)

bronze-processor: env ## Check one day's processor CSV; load it or quarantine it (e.g. make bronze-processor day=2026-01-05)
	uv run $(ENV_FILE) python -m ingestion.bronze_processor $(day)

dag-test: ## Run ONE task of the nightly DAG by hand (e.g. make dag-test task=bronze_postgres day=2026-01-05)
	docker compose exec airflow airflow tasks test lendstack_daily $(task) $(day)

backfill: ## Re-run a range of days through Airflow (e.g. make backfill from=2026-01-01 to=2026-01-31)
	docker compose exec airflow airflow backfill create --dag-id lendstack_daily --from-date $(from) --to-date $(to) --reprocess-behavior completed --max-active-runs 1

bronze-landing: env ## Load new FRED and CFPB landing files into bronze (needs postgres + rustfs)
	uv run $(ENV_FILE) python -m ingestion.bronze_landing

lakehouse-cleanup: env ## Drop Iceberg versions older than 7 days + unused files (dry=1: report only; keep=DAYS)
	uv run $(ENV_FILE) python -m ingestion.lakehouse_cleanup $(if $(dry),--dry-run,) $(if $(keep),--keep-days $(keep),)
