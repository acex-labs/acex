"""The migration to the driver naming standard moves stored NED ids and the Cisco SMB OS to their new names."""

import importlib.util
from pathlib import Path

import pytest
from acex.database import Connection, DatabaseManager
from alembic import command
from alembic.config import Config
from sqlalchemy import text

MIGRATIONS = Path(__file__).parent.parent / "src/acex/migrations"
MIGRATION = MIGRATIONS / "versions/58e0c4d21941_driver_naming_standard.py"
SPEC = importlib.util.spec_from_file_location("driver_naming_standard", MIGRATION)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="migrating.db"))
    manager.upgrade(MODULE.down_revision)
    with manager.connection.engine.begin() as connection:
        for serial, os, ned_id in [
            ("SN-XE", "cisco_iosxe", "CiscoIOSCLIDriver"),
            ("SN-IOS", "cisco_ios", "CiscoIOSClassicCLIDriver"),
            ("SN-SMB", "cisco_business", "CiscoBusinessCLIDriver"),
            ("SN-JUNOS", "juniper_junos", "JunosCLI"),
            ("SN-OTHER", "arista_eos", "SomeoneElsesDriver"),
        ]:
            connection.execute(
                text(
                    "INSERT INTO asset (vendor, serial_number, os, os_version, hardware_model, ned_id) "
                    "VALUES ('v', :serial, :os, '1', 'm', :ned_id)"
                ),
                {"serial": serial, "os": os, "ned_id": ned_id},
            )
        connection.execute(text("INSERT INTO ztp_method (method, ned) VALUES ('m', 'FortiOSCLIDriver')"))
    return manager


def migrate(db, revision, *, down=False):
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["connection"] = db.connection.engine
    (command.downgrade if down else command.upgrade)(config, revision)


def stored(db):
    with db.connection.engine.begin() as connection:
        assets = connection.execute(text("SELECT serial_number, os, ned_id FROM asset ORDER BY serial_number")).all()
        ztp = connection.execute(text("SELECT ned FROM ztp_method WHERE method = 'm'")).scalar_one()
    return [tuple(row) for row in assets], ztp


BEFORE = (
    [
        ("SN-IOS", "cisco_ios", "CiscoIOSClassicCLIDriver"),
        ("SN-JUNOS", "juniper_junos", "JunosCLI"),
        ("SN-OTHER", "arista_eos", "SomeoneElsesDriver"),
        ("SN-SMB", "cisco_business", "CiscoBusinessCLIDriver"),
        ("SN-XE", "cisco_iosxe", "CiscoIOSCLIDriver"),
    ],
    "FortiOSCLIDriver",
)


def test_the_upgrade_moves_ned_ids_and_the_os_to_their_new_names(db):
    migrate(db, MODULE.revision)

    assert stored(db) == (
        [
            ("SN-IOS", "cisco_ios", "cisco-ios-cli"),
            ("SN-JUNOS", "juniper_junos", "juniper-junos-cli"),
            ("SN-OTHER", "arista_eos", "SomeoneElsesDriver"),
            ("SN-SMB", "cisco_smb", "cisco-smb-cli"),
            ("SN-XE", "cisco_iosxe", "cisco-iosxe-cli"),
        ],
        "fortinet-fortios-cli",
    )


def test_the_downgrade_gives_back_the_old_names(db):
    migrate(db, MODULE.revision)
    migrate(db, MODULE.down_revision, down=True)

    assert stored(db) == BEFORE
