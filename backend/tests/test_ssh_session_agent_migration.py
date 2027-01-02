"""The migration that lets a site name the agent that opens SSH sessions to its devices."""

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
    "site_ssh_session_agent", MIGRATIONS / "versions/c7d2e9f4a1b8_site_ssh_session_agent.py"
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)
BEFORE, AFTER = MIGRATION.down_revision, MIGRATION.revision


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A database at the revision before, with a site."""
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="migrating.db"))
    manager.upgrade(BEFORE)
    with manager.connection.engine.begin() as connection:
        connection.execute(text("INSERT INTO site (name) VALUES ('hq')"))
    return manager


def columns(engine) -> set[str]:
    return {column["name"] for column in sa.inspect(engine).get_columns("site")}


def should_leave_a_site_without_an_agent(db):
    db.upgrade(AFTER)

    with db.connection.engine.connect() as connection:
        site = connection.execute(text("SELECT name, ssh_session_agent FROM site")).one()
    assert tuple(site) == ("hq", None)


def should_keep_the_site_up_and_back_down(db):
    engine = db.connection.engine
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = engine

    db.upgrade(AFTER)
    assert "ssh_session_agent" in columns(engine)

    command.downgrade(config, BEFORE)
    assert "ssh_session_agent" not in columns(engine)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT name FROM site")).scalar() == "hq"

    db.upgrade(AFTER)
    assert "ssh_session_agent" in columns(engine)
