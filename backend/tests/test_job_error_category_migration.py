"""The migration that adds the kind of failure to a job: a job that failed before keeps its error and has no kind."""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from acex.automation_engine import automationengine  # noqa: F401  (imports every model, so the metadata is whole)
from acex.database import Connection, DatabaseManager
from alembic import command
from alembic.config import Config
from sqlalchemy import text

MIGRATIONS = Path(__file__).parent.parent / "src/acex/migrations"
SPEC = importlib.util.spec_from_file_location(
    "job_error_category", MIGRATIONS / "versions/8d2b6e4a1f93_job_error_category.py"
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)
BEFORE, AFTER = MIGRATION.down_revision, MIGRATION.revision


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A database at the revision before, with a job that failed."""
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="migrating.db"))
    manager.upgrade(BEFORE)
    with manager.connection.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO job (type, state, attempts, error, created_by, created_at)"
                " VALUES ('acex.operations.execute', 'failed', 1, 'PrivilegeFailed: no', 'alice',"
                " '2026-01-01 00:00:00')"
            )
        )
    return manager


def columns(engine) -> set[str]:
    return {column["name"] for column in sa.inspect(engine).get_columns("job")}


def should_leave_a_job_that_failed_before_without_a_kind(db):
    db.upgrade(AFTER)

    with db.connection.engine.connect() as connection:
        job = connection.execute(text("SELECT error, error_category FROM job")).one()
    assert tuple(job) == ("PrivilegeFailed: no", None)


def should_keep_the_job_up_and_back_down(db):
    engine = db.connection.engine
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = engine

    db.upgrade(AFTER)
    assert "error_category" in columns(engine)

    command.downgrade(config, BEFORE)
    assert "error_category" not in columns(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT error FROM job")).scalar() == "PrivilegeFailed: no"

    db.upgrade(AFTER)
    assert "error_category" in columns(engine)
