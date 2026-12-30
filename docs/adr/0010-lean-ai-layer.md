# ADR 0010: lean AI layer: in-memory vectors, BGE-small, MCP for agent access, offline stand-ins

- **Date:** 2026-12-30
- **Status:** Accepted

## Context

The first end-to-end draft needs RAG, document extraction and agent access, all behind veil,
on an 8 GB laptop, and runnable without an LLM API key (none is configured yet).

## Decision

1. **Vectors in memory** (NumPy, normalised embeddings, dot product). 37 chunks need no vector
   database. pgvector needs a different Postgres image; it comes when the corpus grows.
2. **BGE-small** (`BAAI/bge-small-en-v1.5`, ~130 MB, CPU) for embeddings: 97.6 % hit@3 vs 88.1 %
   for MiniLM-L6 on the 42-question set. Plain embedding search, not hybrid: hybrid scored lower
   on paraphrased questions.
3. **MCP server** as the agent interface instead of a custom agent loop: any MCP client (Claude
   Desktop, Claude Code) becomes the SQL writer for "code, not data", with veil's guard in front
   of the data. A LangGraph agent can come later on top of the same tools.
4. **Pluggable LLM, offline stand-ins:** Claude (`claude-opus-5-5`, structured output, server-side
   refusal fallbacks) when `ANTHROPIC_API_KEY` is set; deterministic stand-ins otherwise, so
   pipelines and tests run in CI and offline.
5. New dependencies go in an optional `ai` group (sentence-transformers, mcp), like `privacy`.

## Consequences

- Claude-based scores (extraction accuracy, answer quality) are pending until a key is added.
- The embedding model downloads once from Hugging Face on first use (~130 MB).
