# ADR 0001 — One uv project for the whole monorepo

- **Date:** 2026-11-29
- **Status:** Accepted

## Context

LendStack has many Python parts: simulator, ingestion, Spark jobs, AI layer, API and the
privacy tools. We need one simple way to install dependencies, lint and test all of them,
on an 8 GB laptop and in CI, with one person maintaining it.

## Decision

- **One `pyproject.toml` at the repo root**, managed by **uv**, with a single lockfile `uv.lock`
  committed to git, so laptop and CI install the exact same versions.
- The project is **not packaged** (`package = false`): top-level folders are imported directly
  and tests live in `tests/` (pytest adds the repo root to the import path).
- **ruff** for both linting and formatting; **pytest** for tests.
- **pre-commit** runs ruff through `uv run`, so the hook, `make lint` and CI all use the one
  ruff version from `uv.lock`.
- The **Makefile** is the single entry point; `make check` runs exactly what CI runs.

## Alternatives considered

| Option | Why not (for now) |
|---|---|
| uv workspace (one `pyproject.toml` per folder) | Better isolation, but more config. Only worth it when parts need conflicting dependencies. |
| pip + `requirements.txt` / Poetry | Slower; no single tool that also manages the Python version and the venv. |
| black + flake8 + isort | Three tools doing what ruff does alone, and much slower. |

## Consequences

- Simple: one `uv sync`, one virtual env, one lockfile.
- Risk: heavy libraries (Spark, ML, LLM SDKs) in one env may clash. Airflow runs only inside
  Docker with its own pinned dependencies, so it never enters this env. If a clash appears,
  split the conflicting part into a uv workspace member and write a new ADR.
