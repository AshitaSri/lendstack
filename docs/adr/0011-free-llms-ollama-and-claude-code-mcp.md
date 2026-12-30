# ADR 0011: free LLMs: a local Ollama model for evaluations, Claude Code via MCP for the agent

- **Date:** 2026-12-30
- **Status:** Accepted (extends ADR 0010)

## Context

A Claude Pro subscription covers the Claude apps and Claude Code, but not the Claude API, which
is billed separately. The AI layer had only offline stand-ins without an API key, so it had no
real model scores.

## Decision

1. **Ollama with Qwen2.5 3B as the free default for automated evaluations** (extraction, SQL
   writing, RAG answers). It runs on the laptop's GPU (Metal, ~22 tokens/s, ~2.5 GB RAM), so
   **no data leaves the machine**, which fits the privacy story. Selected by `LLM_PROVIDER`
   (claude | ollama | auto) in `.env`; `make llm-up` / `make llm-down`.
2. **Claude Code via MCP for the agent demo**: `.mcp.json` registers veil's MCP server for the
   project, so Claude Code (covered by Pro) writes SQL through veil's guard.
3. **The Claude API stays optional**: the same evaluations run on it when a key is set.

## Alternatives

| Option | Why not (now) |
|---|---|
| Homebrew Ollama | No prebuilt packages for macOS 14; compiling needs full Xcode. The official GitHub release supports macOS 14 and runs as is |
| Free API tiers (Gemini, Groq) | Rate limits and data terms change; a local model needs no account and sends nothing out |
| A bigger local model (7B+) | ~5 GB RAM: does not fit next to Docker on 8 GB |

## Consequences

- A 3B model is much weaker than Claude at SQL (4/8 vs exact on the tested question); the
  safety layer does not depend on it: every bad query was refused or answered wrongly, never
  leaked.
- Stop Docker before `make llm-up` on an 8 GB machine.
