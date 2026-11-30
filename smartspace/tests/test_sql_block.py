import pytest
from sqlalchemy.exc import IntegrityError

from smartspace.blocks.sql import SQL
from smartspace.blocks.sql_1_1_0 import SQL_1_1_0, split_statements
from smartspace.core import BlockError, BlockSet

MSSQL = "mssql+aioodbc://u:p@localhost:1433/db?driver=ODBC+Driver+17+for+SQL+Server"


@pytest.mark.parametrize(
    "backend, query, expected",
    [
        ("mssql", "SELECT 1", ["SELECT 1"]),
        ("mssql", "SELECT 1;", ["SELECT 1"]),
        ("mssql", "SELECT 1;;", ["SELECT 1"]),
        ("mssql", "  SELECT 1 ;  -- done", ["SELECT 1"]),
        ("mssql", "SELECT 1; SELECT 2", ["SELECT 1", "SELECT 2"]),
        (
            "mssql",
            "SELECT 1; SELECT 2; SELECT 3;",
            ["SELECT 1", "SELECT 2", "SELECT 3"],
        ),
        (
            "mssql",
            "INSERT INTO t (x) VALUES (1);\nINSERT INTO t (x) VALUES (2);",
            ["INSERT INTO t (x) VALUES (1)", "INSERT INTO t (x) VALUES (2)"],
        ),
        ("mssql", "SELECT 'a;b' AS s", ["SELECT 'a;b' AS s"]),
        ("mssql", "SELECT 1 /* a; b */", ["SELECT 1 /* a; b */"]),
        ("mssql", "SELECT 1 -- a; b\n; SELECT 2", ["SELECT 1 -- a; b", "SELECT 2"]),
        ("mssql", "-- only a comment", []),
        ("mssql", "", []),
        ("mssql", " ; ; ", []),
        (
            "mssql",
            "SELECT name, CASE WHEN id = 1 THEN 'first' ELSE 'other' END AS label "
            "FROM vegetables",
            [
                "SELECT name, CASE WHEN id = 1 THEN 'first' ELSE 'other' END AS label "
                "FROM vegetables"
            ],
        ),
        ("mysql", "SELECT 'it\\'s;ok' AS s", ["SELECT 'it\\'s;ok' AS s"]),
        (
            "mysql",
            "CREATE TABLE t (id INT); INSERT INTO t VALUES (1);",
            ["CREATE TABLE t (id INT)", "INSERT INTO t VALUES (1)"],
        ),
        ("postgresql", "SELECT $$x;y$$ AS q", ["SELECT $$x;y$$ AS q"]),
        (
            "postgresql",
            "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ "
            "LANGUAGE plpgsql; SELECT f();",
            [
                "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ "
                "LANGUAGE plpgsql",
                "SELECT f()",
            ],
        ),
        (
            "oracle",
            "SELECT 1 FROM dual; SELECT 2 FROM dual",
            ["SELECT 1 FROM dual", "SELECT 2 FROM dual"],
        ),
        # A backend that has no sqlglot mapping falls back to the generic dialect.
        ("sqlite", "SELECT 1; SELECT 2", ["SELECT 1", "SELECT 2"]),
        ("sqlite", "SELECT 'a;b'", ["SELECT 'a;b'"]),
    ],
)
def test_split_statements(backend, query, expected):
    assert split_statements(query, backend) == expected


@pytest.mark.parametrize(
    "backend, query, expected",
    [
        (
            "mssql",
            "IF 1 = 1 BEGIN INSERT INTO t VALUES (1); INSERT INTO t VALUES (2); END",
            ["IF 1 = 1 BEGIN INSERT INTO t VALUES (1); INSERT INTO t VALUES (2); END"],
        ),
        (
            "mssql",
            "BEGIN INSERT INTO t VALUES (1); IF 1 = 1 BEGIN INSERT INTO t "
            "VALUES (2); END END; INSERT INTO t VALUES (3);",
            [
                "BEGIN INSERT INTO t VALUES (1); IF 1 = 1 BEGIN INSERT INTO t "
                "VALUES (2); END END",
                "INSERT INTO t VALUES (3)",
            ],
        ),
        (
            "mssql",
            "BEGIN DECLARE @i INT = 0; WHILE @i < 3 BEGIN INSERT INTO t "
            "VALUES (@i); SET @i = @i + 1; END END",
            [
                "BEGIN DECLARE @i INT = 0; WHILE @i < 3 BEGIN INSERT INTO t "
                "VALUES (@i); SET @i = @i + 1; END END"
            ],
        ),
        (
            "mssql",
            "BEGIN TRY INSERT INTO t VALUES ('x'); END TRY "
            "BEGIN CATCH INSERT INTO t VALUES (-1); END CATCH",
            [
                "BEGIN TRY INSERT INTO t VALUES ('x'); END TRY "
                "BEGIN CATCH INSERT INTO t VALUES (-1); END CATCH"
            ],
        ),
        # CASE ... END is not a statement block.
        (
            "mssql",
            "INSERT INTO t SELECT CASE WHEN 1 = 1 THEN 7 ELSE 8 END; "
            "INSERT INTO t VALUES (9);",
            [
                "INSERT INTO t SELECT CASE WHEN 1 = 1 THEN 7 ELSE 8 END",
                "INSERT INTO t VALUES (9)",
            ],
        ),
        (
            "postgresql",
            "DO $$ BEGIN INSERT INTO t VALUES (1); INSERT INTO t VALUES (2); END $$;",
            ["DO $$ BEGIN INSERT INTO t VALUES (1); INSERT INTO t VALUES (2); END $$"],
        ),
        (
            "mysql",
            "CREATE PROCEDURE p() BEGIN IF 1 = 1 THEN INSERT INTO t VALUES (5); "
            "END IF; INSERT INTO t VALUES (6); END; CALL p(); DROP PROCEDURE p;",
            [
                "CREATE PROCEDURE p() BEGIN IF 1 = 1 THEN INSERT INTO t VALUES (5); "
                "END IF; INSERT INTO t VALUES (6); END",
                "CALL p()",
                "DROP PROCEDURE p",
            ],
        ),
        # A transaction wrapper is removed: the block's own transaction does the same.
        (
            "mssql",
            "BEGIN TRANSACTION; INSERT INTO t VALUES (4); COMMIT;",
            ["INSERT INTO t VALUES (4)"],
        ),
        (
            "mysql",
            "BEGIN; INSERT INTO t VALUES (4); COMMIT;",
            ["INSERT INTO t VALUES (4)"],
        ),
        (
            "postgresql",
            "BEGIN; INSERT INTO t VALUES (5); END;",
            ["INSERT INTO t VALUES (5)"],
        ),
        (
            "mysql",
            "START TRANSACTION; INSERT INTO t VALUES (1); INSERT INTO t "
            "VALUES (2); COMMIT",
            ["INSERT INTO t VALUES (1)", "INSERT INTO t VALUES (2)"],
        ),
    ],
)
def test_split_statements_keeps_blocks_and_removes_a_transaction_wrapper(
    backend, query, expected
):
    assert split_statements(query, backend) == expected


@pytest.mark.parametrize(
    "query",
    [
        "INSERT INTO t VALUES (1); COMMIT; INSERT INTO t VALUES (2);",
        "BEGIN TRANSACTION; INSERT INTO t VALUES (1); ROLLBACK;",
        "INSERT INTO t VALUES (1); SAVEPOINT a; INSERT INTO t VALUES (2);",
        "BEGIN TRANSACTION; INSERT INTO t VALUES (1);",
        "BEGIN TRANSACTION; INSERT INTO t VALUES (1); COMMIT; "
        "INSERT INTO t VALUES (2);",
    ],
)
def test_split_statements_rejects_other_transaction_statements(query):
    with pytest.raises(BlockError, match="transaction statement"):
        split_statements(query, "mssql")


def test_split_statements_rejects_a_begin_without_an_end():
    with pytest.raises(BlockError, match="match every BEGIN"):
        split_statements("IF 1 = 1 BEGIN INSERT INTO t VALUES (1);", "mssql")


@pytest.mark.parametrize("backend", ["mssql", "MSSQL", "Mssql"])
def test_split_statements_ignores_backend_name_case(backend):
    # `[a;b]` is a bracketed identifier in T-SQL only, so the generic dialect would split it.
    assert split_statements("SELECT [a;b] FROM t", backend) == ["SELECT [a;b] FROM t"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Known limitation: T-SQL accepts statements with no semicolon between them, "
        "and statements are only split on semicolons."
    ),
)
def test_split_statements_misses_t_sql_statements_without_semicolons():
    assert split_statements("SELECT 1 AS a SELECT 2 AS b", "mssql") == [
        "SELECT 1 AS a",
        "SELECT 2 AS b",
    ]


def test_split_statements_reports_unparseable_query():
    with pytest.raises(BlockError, match="Could not parse"):
        split_statements("SELECT 'unterminated", "mssql")


def test_block_name_and_versions():
    assert SQL_1_1_0.name == "SQL"
    assert SQL_1_1_0.version == "1.1.0"

    block_set = BlockSet()
    block_set.add(SQL)
    block_set.add(SQL_1_1_0)
    assert block_set.find("SQL", "1.0.0") is SQL
    assert block_set.find("SQL", "1.1.0") is SQL_1_1_0


def test_block_interface_builds_with_the_result_pin():
    ports = SQL_1_1_0().interface().ports
    assert "result" in ports["run"].outputs


def _block(connection_string: str, query: str) -> SQL_1_1_0:
    block = SQL_1_1_0()
    block.connection_string = connection_string
    block.query = query
    return block


class _FakeResult:
    def __init__(self, rows=None, rowcount=1):
        self.returns_rows = rows is not None
        self._rows = rows or []
        self.rowcount = rowcount

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _FakeConnection:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []

    async def execute(self, stmt, params):
        self.calls.append((str(stmt), params))
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _FakeTransaction:
    def __init__(self, engine):
        self._engine = engine

    async def __aenter__(self):
        return self._engine.connection

    async def __aexit__(self, exc_type, exc, tb):
        self._engine.committed = exc_type is None
        self._engine.rolled_back = exc_type is not None
        return False


class _FakeEngine:
    def __init__(self, outcomes):
        self.connection = _FakeConnection(outcomes)
        self.committed = False
        self.rolled_back = False
        self.disposed = False

    def begin(self):
        return _FakeTransaction(self)

    async def dispose(self):
        self.disposed = True


def _patch_engine(mocker, outcomes) -> _FakeEngine:
    engine = _FakeEngine(outcomes)
    mocker.patch("sqlalchemy.ext.asyncio.create_async_engine", return_value=engine)
    return engine


@pytest.mark.asyncio
async def test_run_executes_every_statement_in_one_transaction(mocker):
    engine = _patch_engine(mocker, [_FakeResult(), _FakeResult()])
    block = _block(
        MSSQL, "INSERT INTO t (x) VALUES (:a); INSERT INTO t (x) VALUES (:b);"
    )

    result = await block.run(a=1, b=2)

    assert result == [1, 1]
    assert engine.connection.calls == [
        ("INSERT INTO t (x) VALUES (:a)", {"a": 1}),
        ("INSERT INTO t (x) VALUES (:b)", {"b": 2}),
    ]
    assert engine.committed and not engine.rolled_back
    assert engine.disposed


@pytest.mark.asyncio
async def test_run_rolls_back_when_a_later_statement_fails(mocker):
    engine = _patch_engine(
        mocker, [_FakeResult(), RuntimeError("duplicate key"), _FakeResult()]
    )
    block = _block(
        MSSQL,
        "INSERT INTO t VALUES (1); INSERT INTO t VALUES (1); INSERT INTO t VALUES (2);",
    )

    with pytest.raises(RuntimeError, match="duplicate key"):
        await block.run()

    assert len(engine.connection.calls) == 2  # the third statement never runs
    assert engine.rolled_back and not engine.committed
    assert engine.disposed


@pytest.mark.asyncio
async def test_run_returns_the_plain_result_for_a_single_statement(mocker):
    _patch_engine(mocker, [_FakeResult(rowcount=3)])
    assert await _block(MSSQL, "UPDATE t SET x = 1;").run() == 3

    _patch_engine(mocker, [_FakeResult(rows=[{"id": 1}])])
    assert await _block(MSSQL, "SELECT id FROM t").run() == [{"id": 1}]

    _patch_engine(mocker, [_FakeResult(rows=[])])
    assert await _block(MSSQL, "SELECT id FROM t WHERE 1 = 0").run() == []


@pytest.mark.asyncio
async def test_run_returns_one_result_per_statement_in_order(mocker):
    _patch_engine(mocker, [_FakeResult(rows=[{"id": 1}]), _FakeResult(rowcount=2)])
    block = _block(MSSQL, "SELECT id FROM t; UPDATE t SET x = 1")

    assert await block.run() == [[{"id": 1}], 2]


@pytest.mark.asyncio
async def test_run_passes_each_statement_only_its_own_params(mocker):
    engine = _patch_engine(mocker, [_FakeResult(rows=[]), _FakeResult(rows=[])])
    block = _block(MSSQL, "SELECT :a AS x; SELECT :a + :b AS y")

    await block.run(a=5, b=1, unused="ignored")

    assert [params for _, params in engine.connection.calls] == [
        {"a": 5},
        {"a": 5, "b": 1},
    ]


@pytest.mark.asyncio
async def test_run_expands_a_list_param_in_every_statement(mocker):
    engine = _patch_engine(mocker, [_FakeResult(rows=[]), _FakeResult(rows=[])])
    block = _block(MSSQL, "SELECT * FROM t WHERE id IN :ids; SELECT 1 WHERE 1 IN :ids")

    await block.run(ids=[1, 2])

    assert [params for _, params in engine.connection.calls] == [
        {"ids": [1, 2]},
        {"ids": [1, 2]},
    ]


@pytest.mark.asyncio
async def test_run_reports_a_missing_param_before_connecting(mocker):
    create_engine = mocker.patch("sqlalchemy.ext.asyncio.create_async_engine")
    block = _block(MSSQL, "SELECT 1 AS a; SELECT :nope AS b")

    with pytest.raises(ValueError, match="Missing params: nope"):
        await block.run()

    create_engine.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query", ["", "   ", ";", " ; ; ", "-- nothing here", "/* nothing */;"]
)
async def test_run_rejects_an_empty_query_before_connecting(query, mocker):
    create_engine = mocker.patch("sqlalchemy.ext.asyncio.create_async_engine")

    with pytest.raises(BlockError, match="query is empty"):
        await _block(MSSQL, query).run()

    create_engine.assert_not_called()


@pytest.mark.asyncio
async def test_run_applies_all_statements_or_none_on_a_real_database(tmp_path):
    pytest.importorskip("aiosqlite")
    url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"

    await _block(url, "CREATE TABLE veg (name TEXT PRIMARY KEY)").run()

    inserted = await _block(
        url,
        "INSERT INTO veg (name) VALUES ('onion'); INSERT INTO veg (name) VALUES ('potato');",
    ).run()
    assert inserted == [1, 1]

    # The second insert breaks the primary key, so the first one must be undone too.
    failing = _block(
        url,
        "INSERT INTO veg (name) VALUES ('carrot'); "
        "INSERT INTO veg (name) VALUES ('onion'); "
        "INSERT INTO veg (name) VALUES ('leek');",
    )
    with pytest.raises(IntegrityError):
        await failing.run()

    rows = await _block(url, "SELECT name FROM veg ORDER BY name").run()
    assert rows == [{"name": "onion"}, {"name": "potato"}]
