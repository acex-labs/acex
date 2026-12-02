"""A driver name is stored without the spaces around it, and a logical node that does not exist is a 404."""

import asyncio
from types import SimpleNamespace

import pytest
from acex.database import Connection, DatabaseManager
from acex.inventory.asset_service import AssetService
from acex.inventory.logical_node_service import LogicalNodeService
from acex.models import Asset, LogicalNode
from acex.plugins.adaptors.asset_adapter import AssetAdapter
from acex.plugins.integrations.database import DatabasePlugin
from acex_devkit.models.asset import AssetUpdate
from fastapi import HTTPException


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = DatabaseManager(Connection(backend="sqlite", dbname="inventory.db"))
    db.create_tables()
    return db


@pytest.fixture
def assets(db):
    return AssetService(
        AssetAdapter(DatabasePlugin(db, Asset)), hardware_models=SimpleNamespace(enable_for_asset=lambda *a, **k: None)
    )


@pytest.mark.parametrize(("given", "stored"), [(" FortiOSCLIDriver\t", "FortiOSCLIDriver"), ("   ", None)])
def test_a_driver_name_is_stored_without_the_spaces_around_it(assets, given, stored):
    created = asyncio.run(
        assets.create(
            Asset(
                vendor="cisco", os="cisco_business", hardware_model="C1300-48P-4X", serial_number="SN-1", ned_id=given
            )
        )
    )

    assert asyncio.run(assets.get(created.id)).ned_id == stored


def test_a_changed_driver_name_is_trimmed_too(assets):
    created = asyncio.run(
        assets.create(Asset(vendor="cisco", os="cisco_business", hardware_model="C1300-48P-4X", serial_number="SN-2"))
    )

    asyncio.run(assets.update(str(created.id), AssetUpdate(ned_id="CiscoIOSCLIDriver ")))

    assert asyncio.run(assets.get(created.id)).ned_id == "CiscoIOSCLIDriver"


@pytest.mark.parametrize("read", ["get", "compile", "get_configuration"])
def test_a_logical_node_that_does_not_exist_is_a_404(db, read):
    service = LogicalNodeService(
        DatabasePlugin(db, LogicalNode), config_compiler=None, integrations=None, db_manager=db
    )

    with pytest.raises(HTTPException) as caught:
        asyncio.run(getattr(service, read)("999"))

    assert caught.value.status_code == 404
