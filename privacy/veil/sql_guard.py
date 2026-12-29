"""veil step 10: the SQL guard for "code, not data".

An AI writes SQL against a table it has never seen real rows of. Before that SQL runs on the real
data, the guard parses it (sqlglot) and only lets through queries whose result can't single out
a person:

  1. exactly one SELECT; no DDL/DML, no UNION, no CTEs, no subqueries, no window functions
  2. only the allowed tables, no table functions (read_csv(...), etc.)
  3. aggregates only: every output column is COUNT/SUM/AVG of something, or a GROUP BY key.
     MIN, MAX, MEDIAN, percentiles, ANY_VALUE, LIST/STRING_AGG are refused: each returns one
     real person's exact value, even inside a big group
  4. only allowlisted functions (rounding, CASE, CAST, COALESCE, date parts...); anything
     unknown is refused, so new engine features can't open a hole
  5. the guard adds COUNT(*) AS _veil_group_size; after running, groups smaller than
     MIN_GROUP_SIZE are removed from the result (small-group suppression), then at most
     MAX_RESULT_ROWS rows are returned

The engine is locked down as well (no file or network access, no settings changes), so a query
that slipped past the guard still couldn't read anything but the in-memory table.

Not covered (next level): differencing attacks (two allowed queries whose difference is one
person) need query auditing or differential-privacy noise.
"""

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

MIN_GROUP_SIZE = 10
MAX_RESULT_ROWS = 500
GROUP_SIZE_COLUMN = "_veil_group_size"

ALLOWED_AGGREGATES = (exp.Count, exp.Sum, exp.Avg)
ALLOWED_SCALARS = (
    exp.And,  # sqlglot models AND / OR as functions
    exp.Or,
    exp.Round,
    exp.Abs,
    exp.Floor,
    exp.Ceil,
    exp.Cast,
    exp.TryCast,
    exp.Case,
    exp.If,
    exp.Coalesce,
    exp.Lower,
    exp.Upper,
    exp.Year,
    exp.Month,
    exp.Extract,
    exp.DateTrunc,
    exp.Nullif,
)


class Rejected(ValueError):
    """The query could reveal individual rows: it is not run."""


@dataclass(frozen=True)
class GuardedQuery:
    original: str
    to_run: str  # the original + the group-size column


def _fail(reason: str):
    raise Rejected(reason)


def _is_group_key(expression: exp.Expression, keys: list[exp.Expression], position: int) -> bool:
    plain = expression.unalias() if isinstance(expression, exp.Alias) else expression
    for key in keys:
        if isinstance(key, exp.Literal) and key.is_int and int(key.this) == position:
            return True  # GROUP BY 1, 2 ...
        if key == plain:
            return True
        if (
            isinstance(expression, exp.Alias)
            and isinstance(key, exp.Column)
            and key.name == expression.alias
            and not key.table
        ):
            return True  # GROUP BY <alias>
    return False


def check(sql: str, allowed_tables: set[str]) -> GuardedQuery:
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except sqlglot.errors.ParseError as error:
        _fail(f"could not parse the SQL: {str(error).splitlines()[0]}")
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        _fail("exactly one statement is allowed")
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        _fail(f"only SELECT is allowed, got {tree.key.upper()}")

    # 1. one plain SELECT
    for kind, name in [
        (exp.With, "CTEs (WITH)"),
        (exp.Union, "UNION"),
        (exp.Window, "window functions"),
        (exp.Join, "joins"),
        (exp.Lateral, "LATERAL"),
    ]:
        if tree.find(kind):
            _fail(f"{name} are not allowed")
    if any(select is not tree for select in tree.find_all(exp.Select)):
        _fail("subqueries are not allowed")

    # 2. allowed tables only
    tables = list(tree.find_all(exp.Table))
    if not tables:
        _fail("the query must read from an allowed table")
    for table in tables:
        if not isinstance(table.this, exp.Identifier) or table.name.lower() not in allowed_tables:
            _fail(f"table {table.sql()!r} is not allowed; use one of {sorted(allowed_tables)}")

    # 4. allowlisted functions only
    for func in tree.find_all(exp.Func):
        if isinstance(func, exp.AggFunc) and not isinstance(func, ALLOWED_AGGREGATES):
            _fail(f"{func.sql_name()} is not allowed: it can return one person's exact value")
        if not isinstance(func, ALLOWED_AGGREGATES + ALLOWED_SCALARS):
            name = func.name if isinstance(func, exp.Anonymous) else func.sql_name()
            _fail(f"function {name.upper()} is not allowed")

    # 3. aggregates or GROUP BY keys only
    group = tree.args.get("group")
    keys = list(group.expressions) if group else []
    for position, column in enumerate(tree.expressions, start=1):
        if isinstance(column, exp.Star):
            _fail("SELECT * returns individual rows")
        if column.find(*ALLOWED_AGGREGATES):
            continue
        if isinstance(column.unalias(), exp.Literal):
            continue
        if _is_group_key(column, keys, position):
            continue
        _fail(f"{column.sql()!r} is a row-level value: aggregate it or GROUP BY it")
    if not keys and not any(c.find(*ALLOWED_AGGREGATES) for c in tree.expressions):
        _fail("the query must aggregate (COUNT, SUM or AVG)")

    # 5. add the group size so small groups can be suppressed after running
    to_run = tree.copy()
    to_run.select(exp.alias_(exp.Count(this=exp.Star()), GROUP_SIZE_COLUMN), copy=False)
    return GuardedQuery(original=sql, to_run=to_run.sql(dialect="duckdb"))


def suppress_small_groups(rows: list[dict]) -> tuple[list[dict], int]:
    """Drop groups under MIN_GROUP_SIZE and the helper column, then cap the row count.
    Suppress first, cap second: a LIMIT inside the query would cut rows before small groups
    are removed. Returns (rows, groups hidden)."""
    kept = [r for r in rows if r[GROUP_SIZE_COLUMN] >= MIN_GROUP_SIZE]
    hidden = len(rows) - len(kept)
    clean = [{k: v for k, v in r.items() if k != GROUP_SIZE_COLUMN} for r in kept]
    return clean[:MAX_RESULT_ROWS], hidden
