# CLAUDE.md — LendStack

## What this project is
LendStack is a simulated lending company with a full data platform, a privacy layer, and an AI layer on top. It is a **portfolio project** for Data + AI engineer roles. Read `PLAN.md` (overall order and weekly schedule) and `PRIVACY_PLAN.md` (the privacy layer: loansynth + veil) at the start of every session.

Six layers: fake company (sources) → ingestion (batch, streaming, APIs) → lakehouse (bronze/silver/gold) → privacy layer (loansynth, veil, audit log) → AI layer → serve and watch (API, dashboards, evals, CI/CD, cloud).

## About me
- Data engineer. Strong in batch pipelines, Spark, SQL, Airflow. New to: streaming, API ingestion, building a lakehouse from scratch, AI/LLMs, evals, CI/CD, cloud.
- Treat me as a beginner in the new areas: explain in plain words first, then the technical term.
- Goal: every phase becomes a portfolio piece + a LinkedIn post. LinkedIn focuses on the AI and privacy side.

## Hard rules
- Only synthetic or public data. Never use or mention any employer, client, employer code, data or internal tools — not in code, commits, READMEs, or post drafts.
- Repo stays private until I decide to make it public.
- Diagnostic queries and data profiling: use counts, lengths and flags — don't print raw PII-like values.
- Everything must run locally with `make up` (Docker Compose) before any cloud work.

## How to work with me
- Follow `PLAN.md` phase by phase, one task at a time. Don't jump ahead. Use the **Weekly schedule** to know what this week's goal is.
- You can write most of the code, but I must be able to explain every part in an interview. After each task, ask me 2–3 short questions about why it works this way, and explain anything I get wrong.
- Before writing code for a task: explain in 2–3 lines what we're building and why.
- Prefer simple, readable code over clever code. Add tests for every pipeline step.
- When a big choice comes up (tool, pattern, tradeoff), write a short ADR in `docs/adr/`.
- After finishing a task: tick it in `PLAN.md` and add one line to the Progress log.
- At the end of a phase: update the README section with results (numbers!), and draft a LinkedIn post (problem → what I built → one number → one lesson).

## Stack and conventions
- Python 3.12, `uv`, `ruff`, `pytest`, `pre-commit`
- Postgres, MongoDB, RustFS (S3-compatible, replaces MinIO — see ADR 0002), Iceberg, Spark, Trino, dbt, Airflow, Kafka/Redpanda + Debezium
- AI: LLM APIs, Pydantic, LangGraph, pgvector/Qdrant, Langfuse, MCP
- API: FastAPI (async). Infra: Docker Compose, GitHub Actions, Terraform (AWS)
- Folder layout: `simulator/ ingestion/ spark/ dbt/ airflow/ ai/ api/ ui/ infra/ docs/adr/`

## Current status
Phase 0 — done (2026-11-30): `make up` works, CI green. Next: Phase 1, Week 2 (lending OLTP schema in Postgres + simulator v1). See Progress log in `PLAN.md`.

## Machine limits
- MacBook Air, Apple Silicon (arm64), 8 GB RAM. Docker gets ~4 GB.
- Only start the Docker services the current task needs; stop them after (`docker compose stop`).
- Prefer lightweight options: Airflow standalone/LocalExecutor (no Celery/Redis), Redpanda instead of Kafka+Zookeeper, Spark in local mode with small memory, DuckDB/polars for small jobs.
- Use arm64-compatible images.
