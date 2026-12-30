# AI layer (lean first draft)

Every AI feature goes through [veil](veil.md): no real customer detail reaches a model.

| Piece | What it does | Result |
|---|---|---|
| [RAG over policies](#rag-over-lending-policies) | answers policy questions from 12 lending policy documents, with citations | embeddings: **97.6 % hit@3**, MRR 0.927 on 42 questions |
| [Extraction](#document-extraction-through-veil) | borrower letters → typed records (Pydantic), masked first | rules baseline 36 % full records; **0 / 50 leaks**; Claude scored when a key is set |
| [MCP server](#mcp-server-veil-for-any-ai-agent) | lets any AI agent query loans and search policies through veil | 4 tools; the agent writes the SQL, veil guards it |
| ["Code, not data"](veil.md#step-10-code-not-data-the-ai-answers-questions-without-seeing-a-real-row) | an AI analyses the loan table without seeing a real row | 8 / 8 exact, 15 / 15 leak attempts refused |

LLM: the Claude API (`claude-opus-5-5`) when `ANTHROPIC_API_KEY` is set in `.env`; otherwise
offline stand-ins, so every pipeline and test runs without a key. Decision record:
[ADR 0010](adr/0010-lean-ai-layer.md).

## RAG over lending policies

`ai/rag/`: 12 synthetic policy documents (late fees, delinquency and charge-off, escrow, early
payoff, hardship, autopay, payment methods, address changes, complaints, credit reporting, loan
products, personal data), consistent with the simulator's rules. One chunk per section: 37.

```bash
make rag-eval
make rag-ask q="Is there a penalty if I pay off my loan early?"
```

42 labelled questions, worded the way a borrower asks and avoiding the documents' words where
possible ("What happens if I stop paying for four months?" → the charge-off section):

| Method | hit@1 | hit@3 | MRR |
|---|---|---|---|
| BM25 (keywords, implemented in ~30 lines) | 52.4 % | 76.2 % | 0.658 |
| Embeddings, MiniLM-L6 | 69.0 % | 88.1 % | 0.804 |
| **Embeddings, BGE-small (chosen)** | **88.1 %** | **97.6 %** | **0.927** |
| Hybrid (BM25 + BGE, reciprocal rank fusion) | 64.3 % | 88.1 % | 0.759 |

- **Hybrid was worse here, not better.** Questions are paraphrased, so keyword ranks are mostly
  noise and fusing them pulls the right section down. Hybrid helps when queries contain exact
  terms (codes, product names); measure before assuming it.
- The embedding model mattered more than the method: BGE-small beat MiniLM by 19 points at hit@1.
- **Caveats:** the documents and questions were written by the same person, and the model was
  chosen on this set. An independent question set is next-level work.

**Answering through veil:** the question is masked (a borrower may paste an SSN into it), the top
3 sections are added as numbered excerpts, and the LLM must cite them as `[section-id]`.
Retrieval runs locally, so the raw question never leaves the machine.

```
question  : My SSN is 123-45-6789. Is there a penalty if I pay off my car loan early?
LLM gets  : ... Question: My SSN is [SSN_1]. Is there a penalty if I pay off my car loan early?
answer    : There is no prepayment penalty. ... [early-payoff#prepayment-penalty]
```

## Document extraction through veil

`ai/extract/`: 50 generated borrower letters with known answers. Six request types, phrased
indirectly ("I was laid off" = hardship, "settle the remaining balance in full" = payoff quote),
amounts and dates in mixed formats (`$1,234.50`, `1234.50 dollars`, `03/14/2026`,
`14 March 2026`).

```
letter ─► veil mask ─► extractor fills LoanRequest ─► placeholders in fields restored
          (names, phones, loan numbers -> placeholders)    ("[LOAN_NUMBER_1]" -> "LN-...")
```

`LoanRequest` (Pydantic): `request_type` (6 values), `loan_number`, `amount_usd`,
`effective_date`, `urgent`. Claude uses structured output, so its reply always validates.

```bash
make extract-eval
```

| Extractor | Full records right | request type | loan number | amount | date | urgent | Leaks |
|---|---|---|---|---|---|---|---|
| Rules (keywords + regex, offline baseline) | **36 %** | 92 % | 100 % | 80 % | 58 % | 96 % | **0 / 50** |
| Claude (`claude-opus-5-5`) | runs when `ANTHROPIC_API_KEY` is set | | | | | | |

- The rules baseline fails on what needs understanding: dates in other formats, amounts written
  as "dollars", request types implied rather than named. That is the gap the LLM is for.
- **Leaks = 0 / 50:** no real loan number or name appeared in any text an extractor received.

## MCP server: veil for any AI agent

`ai/mcp_server.py`: the Model Context Protocol lets an agent (Claude Desktop, Claude Code, ...)
call tools. Here the **agent itself writes the SQL**, so "code, not data" runs with a real LLM in
the loop, and the agent never receives a real row.

| Tool | Returns |
|---|---|
| `describe_loans_table` | schema, notes, value lists and 5 **synthetic** rows |
| `query_loans(sql)` | aggregates from the real loans through the SQL guard, or the refusal reason |
| `search_policies(question)` | the 3 best policy sections with ids |
| `mask_text(text)` | the text with placeholders (the mapping is never returned) |

```bash
make mcp                                   # stdio server
claude mcp add veil -- make -C /path/to/lendstack -s mcp   # register in Claude Code
```

Example tool calls (from the tests):

```
query_loans("select status, count(*) as n, round(avg(case when ever_30_days_late then 1 else 0 end)*100,2) as pct_late from loans group by status")
  -> answered: paid_off 790 (0.0 %), active 9,550 (0.87 %), charged_off 292 (100 %)
query_loans("select max(annual_income) from loans")
  -> refused: MAX is not allowed: it can return one person's exact value
```

## Next level

- Claude scores for extraction and RAG answers (needs the key); an LLM-as-judge for answer
  faithfulness
- pgvector in Postgres instead of in-memory vectors; a reranker
- LangGraph agent combining the tools; prompt-injection tests on the MCP tools
