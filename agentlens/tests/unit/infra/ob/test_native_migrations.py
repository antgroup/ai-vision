import importlib.util
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from agentlens.infra.ob.models import TaskCheckpointModel

_path = Path(__file__).resolve().parents[4] / "native" / "migrations.py"
_spec = importlib.util.spec_from_file_location("agentlens_migrations", _path)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
NativeScriptDirectory = _module.NativeScriptDirectory


def test_source_revision_graph_matches_standard_alembic():
    migrations = Path(__file__).resolve().parents[4] / "obschema" / "migrations"
    standard = ScriptDirectory(str(migrations))
    native = NativeScriptDirectory(str(migrations))
    expected = [(item.revision, item.down_revision) for item in standard.walk_revisions()]
    assert [(item.revision, item.down_revision) for item in native.walk_revisions()] == expected
    assert native.get_heads() == ["015"]


def test_duplicate_revision_source_and_native_are_rejected(tmp_path):
    import importlib.machinery

    import pytest

    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "001_example.py").write_text("revision = '001'\ndown_revision = None\n")
    (versions / ("001_example" + importlib.machinery.EXTENSION_SUFFIXES[0])).touch()
    with pytest.raises(RuntimeError, match="multiple artifacts"):
        NativeScriptDirectory(str(tmp_path)).get_heads()


def test_config_factory_preserves_native_revision_loader():
    migrations = Path(__file__).resolve().parents[4] / "obschema" / "migrations"
    config = Config()
    config.set_main_option("script_location", str(migrations))
    directory = NativeScriptDirectory.from_config(config)
    assert isinstance(directory, NativeScriptDirectory)
    assert directory.get_heads() == ["015"]


def test_checkpoint_migration_and_bootstrap_match_orm():
    schema = Path(__file__).resolve().parents[4] / "obschema"
    migration = ScriptDirectory(str(schema / "migrations")).get_revision("015")
    model = TaskCheckpointModel.__table__
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.module.upgrade()
            database = inspect(connection)
            assert [(c["name"], c["nullable"]) for c in database.get_columns(model.name)] == [
                (c.name, c.nullable) for c in model.columns
            ]
            assert database.get_pk_constraint(model.name)["constrained_columns"] == ["id"]
            assert database.get_unique_constraints(model.name)[0]["column_names"] == ["task_uuid"]
            assert database.get_indexes(model.name)[0]["column_names"] == ["expires_at", "id"]
            migration.module.downgrade()
            assert model.name not in inspect(connection).get_table_names()
    engine.dispose()

    ddl = (schema / "ddl.sql").read_text()
    checkpoint = ddl.split(f"CREATE TABLE `{model.name}` (", 1)[1].split(") AUTO_INCREMENT", 1)[0]
    columns = [line.split("`")[1] for line in checkpoint.splitlines() if line.startswith("  `")]
    assert columns == list(model.columns.keys())
    assert "PRIMARY KEY (`id`)" in checkpoint
    assert "UNIQUE KEY `uk_task_checkpoint_task` (`task_uuid`)" in checkpoint
    assert "KEY `idx_task_checkpoint_expiry` (`expires_at`, `id`)" in checkpoint
    assert f"VALUES ('{migration.revision}')" in ddl
