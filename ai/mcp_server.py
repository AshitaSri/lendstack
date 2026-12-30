"""veil as an MCP server: any AI agent (Claude Desktop, Claude Code, ...) can analyse the loans
and answer policy questions without a real row or a raw personal detail ever reaching it.

Tools:
  describe_loans_table  the schema, value lists and 5 SYNTHETIC rows: all the agent learns
  query_loans           the agent's own SQL, run through veil's guard on the real loans;
                        returns aggregates (small groups hidden) or the reason it was refused
  search_policies       the 3 most relevant lending policy sections
  mask_text             text with personal details replaced by placeholders (the mapping
                        never leaves veil)

The agent is the SQL writer here, so this is "code, not data" with a real LLM in the loop.

Run: make mcp   (stdio). Claude Code: claude mcp add veil -- make -C <repo> mcp
"""

from functools import lru_cache

from mcp.server.mcpserver import MCPServer

server = MCPServer(
    name="veil",
    log_level="WARNING",
    instructions=(
        "Analyse a lender's loan table without seeing real rows. Call describe_loans_table "
        "first, then write aggregate SQL (COUNT, SUM, AVG with GROUP BY) for query_loans. "
        "If a query is refused, read the reason and rewrite it."
    ),
)


@lru_cache(maxsize=1)
def _analyst():
    from privacy.veil.code_not_data import Analyst, ScriptedSQLWriter, load_tables

    real, synthetic = load_tables()
    return Analyst(real, synthetic, ScriptedSQLWriter({}))  # the MCP client writes the SQL


@lru_cache(maxsize=1)
def _retriever():
    from ai.rag.retrieve import Retriever

    return Retriever()


@lru_cache(maxsize=1)
def _detector():
    from privacy.veil.names import detect_all

    return detect_all


@server.tool()
def describe_loans_table() -> str:
    """Schema, column notes, value lists and 5 synthetic example rows of the `loans` table."""
    return _analyst().context


@server.tool()
def query_loans(sql: str) -> dict:
    """Run one aggregate SQL query on the real loans through veil's guard.

    Only COUNT, SUM and AVG (or GROUP BY keys) may be selected; groups under 10 loans are
    removed. Returns {"decision", "rows", "groups_hidden", "reason"}.
    """
    answer = _analyst().run(sql)
    return {
        "decision": answer.decision,
        "rows": [{k: _plain(v) for k, v in row.items()} for row in answer.rows],
        "groups_hidden": answer.groups_hidden,
        "reason": answer.reason,
    }


@server.tool()
def search_policies(question: str) -> list[dict]:
    """The 3 lending policy sections most relevant to the question, with their ids."""
    return [{"id": c.id, "text": c.text} for c in _retriever().search(question, k=3)]


@server.tool()
def mask_text(text: str) -> str:
    """Replace names, SSNs, cards, account and loan numbers, phones, emails and addresses with
    placeholders. The placeholder-to-value mapping is not returned."""
    from privacy.veil.mask import Session, mask

    masked, _ = mask(text, Session(), _detector())
    return masked


def _plain(value):
    """DuckDB/pandas numbers -> plain JSON numbers."""
    if hasattr(value, "item"):
        return value.item()
    return value


if __name__ == "__main__":
    server.run("stdio")
