"""The migration that keeps the sessions that end in the session proxy and the lines typed in them."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from acex.automation_engine import automationengine  # noqa: F401  (imports every model, so the metadata is whole)
from acex.database import Connection, DatabaseManager
from acex.models.ssh_session import SshSessionCommandRow, SshSessionRow
from alembic import command
from alembic.config import Config
from sqlalchemy import text

MIGRATIONS = Path(__file__).parent.parent / "src/acex/migrations"
SPEC = importlib.util.spec_from_file_location(
    "ssh_session_proxy", MIGRATIONS / "versions/e4a8c2d6b9f1_ssh_session_proxy.py"
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)
BEFORE, AFTER = MIGRATION.down_revision, MIGRATION.revision


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="migrating.db"))
    manager.upgrade(BEFORE)
    return manager


def tables(engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names())


def should_make_the_two_tables_the_models_describe(db):
    db.upgrade(AFTER)
    inspector = sa.inspect(db.connection.engine)

    for model in (SshSessionRow, SshSessionCommandRow):
        table = model.__table__
        assert {c["name"] for c in inspector.get_columns(table.name)} == {c.name for c in table.columns}
    assert inspector.get_pk_constraint("ssh_session_command")["constrained_columns"] == ["session_id", "seq"]


def should_keep_a_session_with_its_lines_and_remove_them_together(db):
    db.upgrade(AFTER)
    engine = db.connection.engine
    now = datetime.now(UTC)
    with engine.begin() as connection:
        connection.execute(text("PRAGMA foreign_keys=ON"))
        connection.execute(
            text(
                "INSERT INTO ssh_session (id, actor, node_id, hostname, agent_id, target, mode, opened_at, expires_at,"
                " commands) VALUES ('s1', 'alice', 7, 'sw1', 'site-a', '10.1.2.3:22', 'proxy', :now, :now, 0)"
            ),
            {"now": now},
        )
        connection.execute(
            text("INSERT INTO ssh_session_command (session_id, seq, at, line) VALUES ('s1', 1, :now, 'show version')"),
            {"now": now},
        )
        connection.execute(text("DELETE FROM ssh_session WHERE id = 's1'"))
        assert connection.execute(text("SELECT count(*) FROM ssh_session_command")).scalar() == 0


def should_go_back_down_and_up_again(db):
    engine = db.connection.engine
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = engine

    db.upgrade(AFTER)
    assert {"ssh_session", "ssh_session_command"} <= tables(engine)

    command.downgrade(config, BEFORE)
    assert not {"ssh_session", "ssh_session_command"} & tables(engine)

    db.upgrade(AFTER)
    assert {"ssh_session", "ssh_session_command"} <= tables(engine)
