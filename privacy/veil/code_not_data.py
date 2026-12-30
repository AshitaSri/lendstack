"""veil step 10: "code, not data": an AI answers questions about loans without seeing a real row.

  question ──► the AI sees: schema + column notes + 5 SYNTHETIC sample rows (loansynth, TVAE
               with business rules, privacy check passed). Never a real row.
           ──► the AI writes SQL
           ──► sql_guard: aggregates only, allowed table/functions only  (refused? the reason
               goes back to the AI for one more try)
           ──► runs inside, on the REAL loans, in a locked DuckDB (no files, no network)
           ──► groups under 10 loans are removed; the result is scanned for personal data
           ──► only the aggregate table comes back

SQL writers:
  ClaudeSQLWriter    the Claude API (needs ANTHROPIC_API_KEY)
  OllamaSQLWriter    a local model (providers.py)
  ScriptedSQLWriter  fixed question -> SQL pairs, for tests and the offline evaluation

Run: make veil-ask q="Which product has the highest share of loans 30+ days late?"
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import pandas as pd

from privacy.loansynth.baseline import DATA_DIR
from privacy.veil.detect import detect
from privacy.veil.sql_guard import MIN_GROUP_SIZE, Rejected, check, suppress_small_groups

TABLE = "loans"
N_SAMPLES = 5
MAX_ATTEMPTS = 2
CLAUDE_MODEL = "claude-opus-5-5"

COLUMN_NOTES = {
    "product_code": "loan product",
    "principal_amount": "amount borrowed, USD",
    "interest_rate": "yearly rate as a fraction (0.065 = 6.5 %)",
    "term_months": "length of the loan in months",
    "monthly_payment": "monthly installment, USD",
    "current_balance": "principal still owed, USD",
    "status": "loan status",
    "months_on_book": "months since the loan was made",
    "credit_score": "borrower credit score, 300-850",
    "annual_income": "borrower yearly income, USD",
    "state": "borrower US state, 2 letters",
    "ever_30_days_late": "true if the loan was ever 30+ days past due",
}
LIST_VALUES_FOR = ["product_code", "status", "term_months"]  # small, non-personal value sets

SQL_RULES = f"""Write exactly one DuckDB SQL query against the table `{TABLE}`.
Rules (queries that break them are refused):
- aggregates only: every output column is COUNT, SUM or AVG of something, or a GROUP BY key
- MIN, MAX, MEDIAN, percentiles and lists are not allowed
- no subqueries, CTEs, joins, UNION or window functions
- groups with fewer than {MIN_GROUP_SIZE} loans are removed from the result
Return only the SQL inside a ```sql code block."""


def describe(real_schema: pd.DataFrame, synthetic: pd.DataFrame, samples: pd.DataFrame) -> str:
    """Everything the AI is told about the data: real column names and types, value lists and
    example rows from the SYNTHETIC table only."""
    lines = [f"Table `{TABLE}` (one row per loan):"]
    for column, dtype in real_schema.dtypes.items():
        note = COLUMN_NOTES.get(column, "")
        lines.append(f"- {column} ({dtype}): {note}")
    for column in LIST_VALUES_FOR:
        values = sorted(synthetic[column].astype(str).unique())
        lines.append(f"Example values of {column}: {', '.join(values)}")
    lines.append("")
    lines.append(f"{len(samples)} example rows (synthetic, not real people):")
    lines.append(samples.round(4).to_csv(index=False).strip())
    return "\n".join(lines)


class SQLWriter(Protocol):
    name: str

    def write(self, question: str, context: str, feedback: str | None) -> str: ...


class ScriptedSQLWriter:
    """Answers from a fixed list. A list of SQL for one question = one try per attempt."""

    name = "scripted"

    def __init__(self, answers: dict[str, str | list[str]]):
        self.answers = {q: [a] if isinstance(a, str) else list(a) for q, a in answers.items()}
        self.seen: list[str] = []  # every context it was given: tests check no real row is there

    def write(self, question: str, context: str, feedback: str | None) -> str:
        self.seen.append(context)
        tries = self.answers[question]
        return tries.pop(0) if len(tries) > 1 else tries[0]


class ClaudeSQLWriter:
    name = CLAUDE_MODEL

    def __init__(self, client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()

    def write(self, question: str, context: str, feedback: str | None) -> str:
        prompt = f"{context}\n\nQuestion: {question}"
        if feedback:
            prompt += f"\n\nYour previous query was refused: {feedback}. Write a new one."
        response = self.client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=SQL_RULES,
            messages=[{"role": "user", "content": prompt}],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return "-- refused"
        text = "".join(block.text for block in response.content if block.type == "text")
        match = re.search(r"```sql\s*(.+?)```", text, re.DOTALL)
        return (match.group(1) if match else text).strip()


@dataclass
class Answer:
    question: str
    decision: str  # "answered" or "refused"
    sql: str
    rows: list[dict] = field(default_factory=list)
    groups_hidden: int = 0
    reason: str = ""
    attempts: int = 0


class Analyst:
    def __init__(self, real: pd.DataFrame, synthetic: pd.DataFrame, writer: SQLWriter):
        import duckdb

        self.writer = writer
        samples = synthetic.sample(n=N_SAMPLES, random_state=42).reset_index(drop=True)
        # From the real data: column names and types only.
        self.context = describe(real.head(0), synthetic, samples)
        self.db = duckdb.connect(
            config={"enable_external_access": False, "lock_configuration": True}
        )
        self.db.register(TABLE, real)

    def run(self, sql: str, question: str = "", attempt: int = 1) -> Answer:
        """Guard -> run on the real data -> suppress small groups -> scan. Any SQL author."""
        try:
            guarded = check(sql, {TABLE})
        except Rejected as refusal:
            return Answer(question, "refused", sql, reason=str(refusal), attempts=attempt)
        rows = self.db.execute(guarded.to_run).fetchdf().to_dict("records")
        rows, hidden = suppress_small_groups(rows)
        # Defence in depth: group labels (text) must never look personal. Numbers are not
        # scanned: a long average such as 0.0634512345678901 can pass a card checksum.
        labels = " | ".join(str(v) for row in rows for v in row.values() if isinstance(v, str))
        if detect(labels):
            return Answer(
                question, "refused", sql, reason="result looked personal", attempts=attempt
            )
        return Answer(question, "answered", sql, rows, hidden, attempts=attempt)

    def ask(self, question: str) -> Answer:
        """The writer writes SQL; a refusal reason goes back to it for one more try."""
        feedback, answer = None, None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            sql = self.writer.write(question, self.context, feedback)
            answer = self.run(sql, question, attempt)
            if answer.decision == "answered" or answer.reason == "result looked personal":
                return answer
            feedback = answer.reason
        return answer


def load_tables(data_dir: Path = DATA_DIR) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(all real loans, the synthetic loans from the rule-enforced TVAE)."""
    real = pd.concat(
        [
            pd.read_parquet(data_dir / "train.parquet"),
            pd.read_parquet(data_dir / "holdout.parquet"),
        ],
        ignore_index=True,
    )
    return real, pd.read_parquet(data_dir / "synthetic_tvae_rules.parquet")


def format_rows(rows: list[dict]) -> str:
    if not rows:
        return "(no rows)"
    return pd.DataFrame(rows).to_string(index=False)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    args = parser.parse_args(argv)
    from privacy.veil.providers import sql_writer

    writer = sql_writer()
    if writer is None:
        raise SystemExit(
            "Asking new questions needs an LLM: start Ollama (free, local) or put\n"
            "ANTHROPIC_API_KEY in .env. `make veil-sql-eval` runs the pipeline on scripted SQL."
        )
    real, synthetic = load_tables()
    answer = Analyst(real, synthetic, writer).ask(args.question)
    print(f"SQL writer: {writer.name}")
    print(f"SQL written by the AI:\n{answer.sql}\n")
    if answer.decision == "answered":
        print(format_rows(answer.rows))
        print(f"\n{answer.groups_hidden} group(s) hidden (fewer than {MIN_GROUP_SIZE} loans)")
    else:
        print(f"Refused: {answer.reason}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
