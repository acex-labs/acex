"""The migration that adds who created an object, who last changed it, and when.

Rows that exist stay as they are with the new columns empty. The columns are added one by one and not in a batch,
because on SQLite a batch rebuilds the table and drops the expression indexes of asset, logical node and node.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from acex.automation_engine import automationengine  # noqa: F401  (imports every model, so the metadata is whole)
from acex.database import Connection, DatabaseManager
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlmodel import SQLModel

MIGRATIONS = Path(__file__).parent.parent / "src/acex/migrations"
SPEC = importlib.util.spec_from_file_location(
    "authorship_columns", MIGRATIONS / "versions/a9d3e7b1c5f2_authorship_columns.py"
)
MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MIGRATION)
BEFORE, AFTER = MIGRATION.down_revision, MIGRATION.revision
INDEXES = {
    "uq_asset_serial_number_norm",
    "uq_logicalnode_hostname_norm",
    "uq_node_logical_node_id",
    "uq_node_asset_ref",
}
COLUMNS = {"created_by", "updated_by", "created_at", "updated_at"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    """A database at the revision before, with a row in each of the tables that have an index on an expression."""
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="migrating.db"))
    manager.upgrade(BEFORE)
    with manager.connection.engine.begin() as connection:
        connection.execute(text("INSERT INTO site (name) VALUES ('sto')"))
        connection.execute(
            text(
                "INSERT INTO asset (vendor, serial_number, os, os_version, hardware_model)"
                " VALUES ('cisco', 'S1', 'cisco_iosxe', '17.9.4a', 'C9300')"
            )
        )
        connection.execute(text("INSERT INTO logicalnode (hostname, role) VALUES ('sw-1', 'core')"))
        connection.execute(
            text(
                "INSERT INTO node (asset_ref_id, asset_ref_type, logical_node_id, created_at, admin_status,"
                " provision_status) VALUES (1, 'asset', 1, '2026-01-01 00:00:00', 'planned', 'unprovisioned')"
            )
        )
    return manager


def columns(engine, table) -> set[str]:
    return {column["name"] for column in sa.inspect(engine).get_columns(table)}


def indexes(engine) -> set[str]:
    with engine.connect() as connection:
        return {n for (n,) in connection.execute(text("SELECT name FROM sqlite_master WHERE name LIKE 'uq_%'"))}


def should_add_every_column_the_models_have(db):
    db.upgrade("head")

    engine = db.connection.engine
    existing = set(sa.inspect(engine).get_table_names())
    for table in SQLModel.metadata.tables.values():
        assert table.name in existing, table.name
        assert COLUMNS & set(table.c.keys()) <= columns(engine, table.name), table.name


def should_leave_the_rows_that_exist_with_the_new_columns_empty(db):
    db.upgrade(AFTER)

    with db.connection.engine.connect() as connection:
        site = connection.execute(text("SELECT created_by, updated_by, created_at, updated_at FROM site")).one()
        node = connection.execute(text("SELECT created_by, updated_by FROM node")).one()
    assert tuple(site) == (None, None, None, None)
    assert tuple(node) == (None, None)


def should_keep_the_rows_and_the_expression_indexes_up_and_back_down(db):
    engine = db.connection.engine
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = engine

    db.upgrade(AFTER)
    assert indexes(engine) == INDEXES

    command.downgrade(config, BEFORE)
    assert not COLUMNS & columns(engine, "site")
    assert indexes(engine) == INDEXES
    with engine.connect() as connection:
        rows = {t: connection.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in ("site", "asset", "node")}
    assert rows == {"site": 1, "asset": 1, "node": 1}

    db.upgrade(AFTER)
    assert indexes(engine) == INDEXES
