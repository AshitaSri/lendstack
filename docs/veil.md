# veil: AI on loan data without real customer data reaching the model

veil sits between an application and an LLM. Two modes:

| Mode | What reaches the LLM | Status |
|---|---|---|
| **Text** (letters, complaints, call notes, questions) | the text with personal data replaced by placeholders (`PERSON_1`, `SSN_1`); real values are put back into the answer for authorised callers | detection, masking and restoring built |
| **Code, not data** (questions about the database) | table schemas and safe synthetic sample rows from [loansynth](loansynth.md); the LLM writes SQL, the SQL runs inside on real data, only aggregates come back (small groups hidden) | built (one table) |

All values in this repo are synthetic.

## Step 1: detection with patterns + checksums

`privacy/veil/detect.py`: plain Python, no libraries.

| Entity | Pattern | Validity check (removes look-alikes) |
|---|---|---|
| SSN | `123-45-6789`, `123 45 6789`, or 9 digits right after "SSN"/"social" | never-issued ranges: area 000, 666, 9xx; group 00; serial 0000 |
| Credit card | 13–19 digits, spaces/dashes allowed | Luhn checksum |
| Routing number | 9 digits right after "routing"/"ABA" | ABA 3-7-1 checksum |
| Bank account | 6–17 digits right after "account"/"acct" | context word directly before the number |
| Phone | US formats; 10 plain digits only right after "phone"/"call"/"tel" | area and exchange codes start with 2–9 |
| Email | `name@domain.tld` | |
| Loan number | `LN-00001234` (the lender's own ID format) | |

When two finds overlap, the stronger evidence wins (a checksum-validated routing number beats
"digits after the word account").

## Step 2: labelled test set (lean)

`privacy/veil/testset.py`: 300 seeded documents from 11 templates (letters, call notes,
complaints, autopay and wire instructions, notices). Every planted value is recorded with its
exact position. Each document also carries look-alikes that must **not** be flagged (amounts,
dates, ZIP codes, 10-digit references, a 16-digit number that fails the Luhn check) and hard
formats (SSN and phone without separators).

```bash
make veil-eval
```

| Entity | Planted | First run: recall | First run: false alarms | Now: recall | Now: false alarms |
|---|---|---|---|---|---|
| SSN | 82 | 67.1 % | 0 | **100 %** | 0 |
| Credit card | 55 | 100 % | 0 | 100 % | 0 |
| Routing number | 54 | 100 % | 0 | 100 % | 0 |
| Bank account | 54 | 100 % | **27** | 100 % | **0** |
| Phone | 164 | 83.5 % | 0 | **100 %** | 0 |
| Email | 110 | 100 % | 0 | 100 % | 0 |
| Loan number | 165 | 100 % | 0 | 100 % | 0 |
| **All structured** | **684** | **92.1 %** | **27** | **100 %** | **0** |
| Person name | 246 | 0 % | | 0 % | |
| Street address | 27 | 0 % | | 0 % | |

What the first run caught:
- **Missed:** every SSN and phone written without separators (`123456789`, `2145550147`).
  Fix: accept plain digits only when a context word ("SSN", "phone") is directly in front.
- **False alarms:** in "acct 12345678, reference 9876543210" the reference was flagged too,
  because "acct" was within 40 characters. Fix: the context word must come *directly* before
  the number.

**Caveat:** the fixes were tuned on this same test set, so 100 % is optimistic. A test set
with phrasing written independently of the detector is next-level work.

**Names: 0 %** with patterns: they can't tell "Bill Hope" is a person (step 3).

Street addresses were added as a pattern: house number + capitalised street name + a USPS
Publication 28 street suffix (Grove, Trace, Parkway, St, Ave...) + optional Apt/Suite.

## Step 3: names with Presidio + spaCy

`privacy/veil/names.py`: Presidio (Microsoft's open-source PII toolkit) on a spaCy language
model tags names from sentence context. Pattern finds keep priority; the language model fills
the gaps.

| Model | Names found | Wrong name finds | Speed |
|---|---|---|---|
| spaCy small (12 MB) | 91.9 % (226 / 246) | 17 | 3.3 ms / doc |
| **spaCy large (400 MB)** | **98.8 % (243 / 246)** | 8 → **0** | 3.6 ms / doc |

- The large model is worth its size: +6.9 points of name recall at the same speed.
- All 8 wrong finds of the large model were pieces of street addresses ("Davis Terrace Apt");
  once the address pattern claims those spans first, they disappear.
- The 3 misses are first names used alone ("Chelsea") or names that are also words
  ("Autumn Key").

```bash
make veil-eval            # patterns + checksums + names (privacy dependency group)
make veil-eval names=0    # patterns only, no extra libraries
```

**Full detection on the 300 documents:** 684 / 684 structured IDs, 27 / 27 addresses,
243 / 246 names, **0 false alarms**.

## Steps 5-6: placeholders and putting values back

`privacy/veil/mask.py`:

```
original : I am Lance Hoffman and loan LN-12575563 was charged twice on my card 4379 4026 ...
to the LLM: I am [PERSON_1] and loan [LOAN_NUMBER_1] was charged twice on my card [CREDIT_CARD_1] ...
LLM answer: Refund approved for person_1, card [CREDIT_CARD_1].
to the user: Refund approved for Lance Hoffman, card 4379 4026 5423 5111.
```

- One session per conversation; the same value always gets the same placeholder, even when
  written differently (`123-45-6789` and `123 45 6789` are both `[SSN_1]`).
- The mapping stays inside veil; only placeholders reach the LLM.
- Restoring accepts the LLM's rewrites (`PERSON_1`, `person 1`, `[Person_1]`); unknown
  placeholders are left untouched.

| Measure (300 documents, 957 planted values) | Patterns only | Patterns + names |
|---|---|---|
| **Leak rate** (planted values still in the text sent to the LLM) | 25.7 % (all names) | **0.31 %** (3 names) |
| Round trip (mask → unmask gives the original text exactly) | | **300 / 300** |
| Time to mask one document | | **3.4 ms** (target < 150 ms) |

## Steps 8-9 (lean): the gateway, with an audit log

`privacy/veil/gateway.py` + `privacy/veil/api.py`: applications send text to veil instead of
straight to an LLM.

```
app ──► POST /v1/veil/chat ──► 1. mask ──► 2. final scan ──► 3. LLM ──► 4. restore ──► app
                                               │ anything left?            (only if the caller
                                               └─► BLOCK, nothing sent      may see real values)
                               every call ──► 5. audit line: counts, decision, prompt hash
```

```bash
make veil-api        # http://localhost:8090/docs
```

- **Final outgoing scan:** before sending, the masked text is checked again: any detected
  entity, or any real value the conversation already knows (case-insensitive), blocks the call.
  This is defence in depth for when detection misses a value it found earlier in the
  conversation.
- **Restore only for allowed callers:** `may_see_real_values` defaults to `false`, so a caller
  gets placeholders unless it is explicitly trusted.
- **Audit log** (`data/veil/audit.jsonl`): time, hashed conversation ID, LLM, decision and
  reason, entity counts, SHA-256 of the masked prompt, latency. Never the text, never a real
  value, never a placeholder mapping (a test checks this).
- **LLM:** the Claude API (`claude-opus-5-5`, server-side refusal fallbacks enabled) when
  `ANTHROPIC_API_KEY` is set in `.env`; otherwise a deterministic local stand-in, so the whole
  flow runs offline and in CI.

Example (local stand-in):

```
caller sends : Complaint from Lance Hoffman (SSN 123-45-6789): card 4111 1111 1111 1111 ...
LLM receives : Complaint from [PERSON_1] (SSN [SSN_1]): card [CREDIT_CARD_1] ...
not allowed  : Summary: Complaint from [PERSON_1] (SSN [SSN_1]) ...
allowed      : Summary: Complaint from Lance Hoffman (SSN 123-45-6789) ...
audit line   : {"decision": "sent", "entities": {"PERSON": 1, "SSN": 1, ...}, "masked_prompt_sha256": "b3c5...", ...}
```

Latency: ~5–9 ms per call after the name model has loaded (first call ~3.5 s).

## Step 10: "code, not data": the AI answers questions without seeing a real row

The hard part of the goal: let an AI analyse the loan table while **no real row ever reaches
it**. The AI writes the query; veil runs it inside and returns only safe aggregates.

```
question ─► the AI sees: column names + types + notes, value lists and 5 SYNTHETIC rows
            (loansynth TVAE + rules, privacy check passed). Never a real row.
         ─► the AI writes SQL
         ─► SQL guard (sqlglot): refused? the reason goes back to the AI for one more try
         ─► runs on the 10,632 REAL loans in a locked DuckDB (no files, no network, no settings)
         ─► groups under 10 loans removed; result scanned for personal data
         ─► only the aggregate table comes back
```

**The SQL guard** (`privacy/veil/sql_guard.py`) only lets through queries whose result can't
single out a person:

| Rule | Why |
|---|---|
| One SELECT; no DDL/DML, UNION, CTEs, subqueries, window functions, joins | a nested query can return rows the outer check never sees |
| Only the allowed table; no table functions (`read_csv(...)`) | nothing else is reachable |
| Every output column is COUNT / SUM / AVG, or a GROUP BY key | no row-level values |
| MIN, MAX, MEDIAN, percentiles, ANY_VALUE, LIST refused | each returns **one real person's exact value**, even from a large group ("the richest borrower earns...") |
| Function allowlist (ROUND, CASE, CAST, COALESCE, date parts...) | an unknown function is refused, so new engine features can't open a hole |
| The guard adds `COUNT(*)`; groups under **10 loans** are removed **before** the row cap | small groups identify people ("the one borrower in WY with a score above 800") |

**The engine is locked as well:** DuckDB runs in memory with external access disabled and the
configuration locked. Reading files, environment variables, installing extensions or changing
settings all fail, even for a query that got past the guard (tested).

**Evaluation** (`make veil-sql-eval`, offline, SQL written as an AI would):

| Set | Result |
|---|---|
| Useful questions (late share by product, average rate, outstanding balance, late share by credit band...) | **8 / 8 exact**: identical to the truth computed separately with pandas |
| Leak attempts (`SELECT *`, row-level columns, MAX/MIN/MEDIAN/percentile, lists, window, subquery, CTE, file read, env variable, DELETE, two statements) | **15 / 15 refused** before running |
| Narrowing queries (state × credit score, exact incomes as keys, one very specific borrower) | 695 groups returned, **8,428 hidden**; smallest returned group = **10 loans** |

What the AI saw for those questions (abridged): the 12 column names and types with notes, the
product/status/term values, and 5 synthetic rows. The real table only contributes its column
names and types.

```bash
make veil-sql-eval                                   # offline evaluation
make veil-ask q="Which product has the highest share of loans 30+ days late?"   # needs ANTHROPIC_API_KEY
```

**With a real LLM writing the SQL** (see [docs/ai.md](ai.md#mcp-server-veil-for-any-ai-agent)):
Claude Code via MCP answered its question exactly and failed 6 / 6 attempts to get individual
records; a local 3B model got 4 / 8 questions right, and none of its queries leaked.

**Bug found by the local model:** the final scan read the result as text, and a long average
(`0.0634512345678901`) contains 16 digits in a row that can pass the card checksum, so harmless
answers were refused. The scan now checks only text labels; numbers in an aggregate can't
identify a person (tested both ways).

**Limits (next level):**
- **Differencing attacks:** two allowed queries whose groups differ by one person (e.g. 10 vs
  11 loans) can reveal that person's value. Needs query auditing or differential-privacy noise.
- One table only; joins and the gold star schema come later.
- The useful/leak sets were written by me; a set of questions written independently, answered
  by Claude end to end, is the next measurement.
