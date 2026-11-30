import datetime
import re
from decimal import Decimal
from typing import Annotated, Any, Dict, List, Union

from smartspace.core import Block, BlockError, Config, Metadata, metadata, step
from smartspace.enums import BlockCategory, InputLanguage

# SQLAlchemy backend name -> sqlglot dialect name. A backend that is not listed
# here is tokenized with sqlglot's generic dialect.
_SQLGLOT_DIALECTS = {
    "mssql": "tsql",
    "mysql": "mysql",
    "postgresql": "postgres",
    "oracle": "oracle",
}

# What one statement produces: its rows for a statement that returns rows,
# otherwise the number of affected rows.
_StatementResult = Union[List[Dict[str, Any]], int]


# Words that follow BEGIN when it starts a transaction instead of a block.
_TRANSACTION_WORDS = {"TRAN", "TRANSACTION", "WORK", "ISOLATION", "READ", "DISTRIBUTED"}

# END IF, END LOOP and so on close that construct, not a BEGIN ... END block.
_ENDS_OTHER_CONSTRUCT = {"IF", "LOOP", "WHILE", "REPEAT", "FOR"}

_BEGIN_TRANSACTION = re.compile(
    r"^(BEGIN|START)(\s+(TRAN|TRANSACTION|WORK))?(\s+\w+)?"
    r"(\s+ISOLATION\s+LEVEL\s+[A-Z ]+|\s+READ\s+(ONLY|WRITE))?$",
    re.IGNORECASE,
)
_END_TRANSACTION = re.compile(
    r"^(COMMIT|END)(\s+(TRAN|TRANSACTION|WORK))?(\s+\w+)?$", re.IGNORECASE
)
_OTHER_TRANSACTION_STATEMENT = re.compile(
    r"^(ROLLBACK|SAVEPOINT|SAVE\s+TRAN|RELEASE)\b"
    r"|^(COMMIT|BEGIN|START)\s+(TRAN|TRANSACTION|WORK)\b",
    re.IGNORECASE,
)


def _tokenize(dialect, query: str, top_level: bool = True) -> list:
    """Tokenize `query` as (token, is_top_level) pairs.

    After END, sqlglot swallows the rest of the statement into one string
    token, which hides a following BEGIN (for example BEGIN CATCH in T-SQL).
    That text is tokenized again so its keywords are counted.
    """
    from sqlglot.errors import TokenError
    from sqlglot.tokens import TokenType

    tokens = dialect.tokenize(query)
    result = []
    i = 0
    while i < len(tokens):
        result.append((tokens[i], top_level))
        following = tokens[i + 1] if i + 1 < len(tokens) else None
        if (
            tokens[i].token_type == TokenType.END
            and following is not None
            and following.token_type == TokenType.STRING
        ):
            try:
                result.extend(_tokenize(dialect, following.text, top_level=False))
            except TokenError:
                result.append((following, top_level))
            i += 2
        else:
            i += 1
    return result


def split_statements(query: str, backend: str) -> List[str]:
    """Split `query` into the statements to run, keeping the original text.

    Statements are separated by semicolons that sit outside string literals,
    comments, dollar-quoted bodies and BEGIN ... END blocks. A trailing
    semicolon, repeated semicolons and comment-only text do not produce a
    statement.

    The block runs every statement in one transaction itself, so a query that
    is wrapped in BEGIN [TRANSACTION] ... COMMIT has the wrapper removed. Any
    other transaction statement (COMMIT, ROLLBACK, SAVEPOINT) is rejected,
    because it would break the all-or-nothing behaviour.
    """
    from sqlglot.dialects.dialect import Dialect
    from sqlglot.errors import TokenError
    from sqlglot.tokens import TokenType

    dialect = Dialect.get_or_raise(_SQLGLOT_DIALECTS.get(backend.lower(), ""))
    try:
        tokens = _tokenize(dialect, query)
    except TokenError as e:
        raise BlockError(f"Could not parse the SQL query: {e}")

    literals = {
        getattr(TokenType, name)
        for name in (
            "STRING",
            "NATIONAL_STRING",
            "IDENTIFIER",
            "RAW_STRING",
            "HEREDOC_STRING",
            "BYTE_STRING",
            "UNICODE_STRING",
            "HEX_STRING",
            "BIT_STRING",
        )
        if hasattr(TokenType, name)
    }

    def word_at(i: int) -> Union[str, None]:
        """The upper-cased keyword at position i, or None for a literal, a
        semicolon or the end of the query."""
        if i >= len(tokens):
            return None
        token = tokens[i][0]
        if token.token_type in literals or token.token_type == TokenType.SEMICOLON:
            return None
        return token.text.upper()

    statements: List[str] = []
    start = 0
    has_tokens = False
    depth = 0  # open BEGIN ... END blocks and CASE expressions
    in_declare = False  # Oracle: DECLARE ... BEGIN ... END;
    for i, (token, top_level) in enumerate(tokens):
        kind = token.token_type
        if kind == TokenType.SEMICOLON and top_level and depth == 0:
            if has_tokens:
                statements.append(query[start : token.start].strip())
            start = token.end + 1
            has_tokens = False
            continue

        has_tokens = True
        if kind == TokenType.SEMICOLON:
            continue
        if kind == TokenType.CASE:
            depth += 1
        elif kind == TokenType.BEGIN:
            following = word_at(i + 1)
            if following is None or following in _TRANSACTION_WORDS:
                pass  # BEGIN; or BEGIN TRANSACTION starts a transaction
            elif in_declare:
                in_declare = False  # the block was already opened by DECLARE
            else:
                depth += 1
        elif kind == TokenType.END:
            if word_at(i + 1) not in _ENDS_OTHER_CONSTRUCT and depth > 0:
                depth -= 1
        elif (
            kind == TokenType.DECLARE
            and backend.lower() == "oracle"
            and depth == 0
            and not in_declare
        ):
            depth += 1
            in_declare = True

    if depth != 0:
        raise BlockError("Could not match every BEGIN with an END in the SQL query.")
    if has_tokens:
        statements.append(query[start:].strip())

    # The block's own transaction already does what a BEGIN ... COMMIT wrapper does.
    if (
        len(statements) >= 2
        and _BEGIN_TRANSACTION.match(statements[0])
        and _END_TRANSACTION.match(statements[-1])
    ):
        statements = statements[1:-1]

    for statement in statements:
        if (
            _BEGIN_TRANSACTION.match(statement)
            or _END_TRANSACTION.match(statement)
            or _OTHER_TRANSACTION_STATEMENT.match(statement)
        ):
            raise BlockError(
                "The query contains a transaction statement (BEGIN, COMMIT, "
                "ROLLBACK or SAVEPOINT). The block already runs every statement "
                "in one transaction, so remove it, or only wrap the whole query "
                "in BEGIN TRANSACTION ... COMMIT."
            )

    return statements


@metadata(
    category=BlockCategory.WEB,
    description=(
        "Executes one or more async SQL statements via SQLAlchemy against any supported database. "
        "The statements run in order inside a single transaction, so if one fails none of them are applied. "
        "Ensure your `connection_string` uses the correct dialect+driver prefix and proper URL encoding. Examples:\n"
        "  • MySQL: mysql+aiomysql://<user>:<password>@<host>:<port>/<dbname>?charset=utf8mb4\n"
        "  • SQL Server (ODBC): mssql+aioodbc://<user>:<password>@<host>:<port>/<dbname>?driver=ODBC+Driver+17+for+SQL+Server\n"
        "  • Oracle (ODBC): oracle+aioodbc://<user>:<password>@<host>:<port>/<servicename>\n"
        "  • PostgreSQL: postgresql+asyncpg://<user>:<password>@<host>:<port>/<dbname>\n"
        "Percent-encode special characters in credentials (e.g., `^` → `%5E`)."
    ),
    icon="fa-database",
    label="sql query, database, sqlalchemy, select, async db, relational, transaction",
)
class SQL_1_1_0(Block):
    connection_string: Annotated[str, Config()]
    query: Annotated[
        str,
        Config(),
        Metadata(
            language=InputLanguage.SQL,
            description=(
                "One or more SQL statements separated by semicolons, e.g. "
                "SELECT * FROM orders WHERE status = :status.\n"
                "\n"
                "The statements run in order inside a single transaction, so if "
                "one fails none of them are applied. Some databases cannot roll "
                "back every kind of statement: MySQL commits DDL such as "
                "CREATE TABLE immediately.\n"
                "\n"
                "A BEGIN ... END block counts as one statement, so its inner "
                "semicolons are allowed. Do not add your own COMMIT, ROLLBACK or "
                "SAVEPOINT: the block commits for you. Wrapping the whole query "
                "in BEGIN TRANSACTION ... COMMIT is accepted and the wrapper is "
                "ignored. Variables declared in one statement are not visible in "
                "the next, so keep DECLARE and the code that uses it inside one "
                "BEGIN ... END block.\n"
                "\n"
                ":name placeholders are bind parameters — each one is filled "
                "from the block's input pin of the same name, safely "
                "parameterised (never string-interpolated). The same pin can "
                "be used in more than one statement.\n"
                "\n"
                "Runs against the connection_string database, so use that "
                "engine's dialect. A single statement returns a list of row "
                "objects if it is a SELECT, otherwise the affected row count. "
                "Several statements return a list with one such result per "
                "statement, in order."
            ),
        ),
    ]

    @step(output_name="result")
    async def run(self, **params) -> Union[_StatementResult, List[_StatementResult]]:
        from sqlalchemy import (
            Boolean,
            Date,
            DateTime,
            Float,
            Integer,
            LargeBinary,
            Numeric,
            String,
            Time,
            bindparam,
            text,
        )
        from sqlalchemy.engine import make_url
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.sql.elements import BindParameter
        from sqlalchemy.types import TypeEngine

        # Split the query and check its params before connecting to the database.
        backend = make_url(self.connection_string).get_backend_name()
        statements = split_statements(self.query, backend)
        if not statements:
            raise BlockError(
                "The SQL query is empty. Provide at least one SQL statement to run."
            )

        parsed = [text(statement) for statement in statements]
        names_per_statement = [set(stmt._bindparams.keys()) for stmt in parsed]
        missing = set().union(*names_per_statement) - set(params)
        if missing:
            raise ValueError(f"Missing params: {', '.join(sorted(missing))}")

        # create the async engine (driver auto-picked from connection_string)
        engine = create_async_engine(self.connection_string, future=True)

        # Python type → SQLAlchemy type map
        type_mapping: Dict[type, TypeEngine] = {
            str: String(),
            int: Integer(),
            float: Float(),
            bool: Boolean(),
            datetime.datetime: DateTime(),
            datetime.date: Date(),
            datetime.time: Time(),
            bytes: LargeBinary(),
            Decimal: Numeric(),
        }

        results: List[_StatementResult] = []
        try:
            # One transaction for every statement: it commits only if they all
            # succeed, and any exception rolls the whole query back.
            async with engine.begin() as conn:
                for stmt, names in zip(parsed, names_per_statement):
                    # Build bindparam objects with correct types
                    binds: List[BindParameter] = []
                    for name in names:
                        val = params[name]
                        if isinstance(val, (list, tuple)):
                            elem_t = type(val[0]) if val else str
                            sql_t = type_mapping.get(elem_t, String())
                            binds.append(bindparam(name, expanding=True, type_=sql_t))
                        else:
                            sql_t = type_mapping.get(type(val), String())
                            binds.append(bindparam(name, type_=sql_t))

                    stmt = stmt.bindparams(*binds)

                    # Execute and fetch
                    result = await conn.execute(
                        stmt, {name: params[name] for name in names}
                    )
                    if result.returns_rows:
                        results.append([dict(r) for r in result.mappings().all()])
                    else:
                        results.append(result.rowcount)
        finally:
            await engine.dispose()

        return results[0] if len(results) == 1 else results
