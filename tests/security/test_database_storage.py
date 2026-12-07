import ast
from pathlib import Path

from sqlalchemy import Boolean, String

from app.database.schema import metadata


def test_no_secret_columns_besides_password_hash() -> None:
    forbidden = ("api_key", "apikey", "token", "secret", "credential", "password")
    for table in metadata.tables.values():
        for column in table.columns:
            if (table.name, column.name) == ("sessions", "csrf_token"):
                assert isinstance(column.type, String)
                assert column.type.length == 43
                continue
            if (table.name, column.name) == ("users", "password_hash"):
                continue
            if (table.name, column.name) in {
                ("users", "must_change_password"),
                ("sessions", "password_change_only"),
            }:
                assert isinstance(column.type, Boolean)
                continue
            assert not any(word in column.name.lower() for word in forbidden), column.name


def test_database_has_no_dynamically_built_sql() -> None:
    code = Path(__file__).parents[2] / "app" / "database"
    sql_calls = {
        "execute",
        "executemany",
        "executescript",
        "exec_driver_sql",
        "text",
        "CheckConstraint",
    }
    for file in code.rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else None
            if name in sql_calls:
                assert isinstance(node.args[0], ast.Constant), f"{file.name}:{node.lineno}"
