import datetime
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


def split_statements(query: str, backend: str) -> List[str]:
    """Split `query` into its non-empty statements, keeping the original text.

    Statements are separated by semicolons that sit outside string literals,
    comments and dollar-quoted bodies. A trailing semicolon, repeated
    semicolons and comment-only text do not produce a statement.
    """
    from sqlglot.dialects.dialect import Dialect
    from sqlglot.errors import TokenError
    from sqlglot.tokens import TokenType

    dialect = Dialect.get_or_raise(_SQLGLOT_DIALECTS.get(backend.lower(), ""))
    try:
        tokens = dialect.tokenize(query)
    except TokenError as e:
        raise BlockError(f"Could not parse the SQL query: {e}")

    statements: List[str] = []
    start = 0
    has_tokens = False
    for token in tokens:
        if token.token_type == TokenType.SEMICOLON:
            if has_tokens:
                statements.append(query[start : token.start].strip())
            start = token.end + 1
            has_tokens = False
        else:
            has_tokens = True

    if has_tokens:
        statements.append(query[start:].strip())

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
