# LendStack developer commands. Run `make` or `make help` to list them.
.DEFAULT_GOAL := help
.PHONY: help install lint format test check clean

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

test: ## Run the test suite
	uv run pytest

check: lint test ## Lint + tests (exactly what CI runs)

clean: ## Remove tool caches
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
