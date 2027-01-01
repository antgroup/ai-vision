"""Fresh and upgraded task tables must use the same local cancellation time."""

from io import StringIO
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import mysql

from agentlens.infra.ob.models import TaskModel


def test_cancel_timestamp_matches_fresh_schema_and_mysql_upgrade():
    schema = Path(__file__).resolve().parents[4] / "obschema"
    scripts = ScriptDirectory(str(schema / "migrations"))
    migration = next(
        item
        for item in scripts.walk_revisions()
        if item.path.endswith("_task_cancel_requested_at.py")
    )
    sql = StringIO()
    context = MigrationContext.configure(
        dialect=mysql.dialect(), opts={"as_sql": True, "output_buffer": sql}
    )
    with Operations.context(context):
        migration.module.upgrade()

    column = TaskModel.__table__.c.cancel_requested_at
    assert column.nullable and column.type.compile(dialect=context.dialect) == "DATETIME"
    assert "ALTER TABLE agentlens_task ADD COLUMN cancel_requested_at DATETIME" in sql.getvalue()
    assert "NOT NULL" not in sql.getvalue()
    ddl = (schema / "ddl.sql").read_text().split("CREATE TABLE `agentlens_task` (", 1)[1]
    assert (
        "`cancel_requested_at` datetime null default null" in ddl.split("PRIMARY KEY", 1)[0].lower()
    )
