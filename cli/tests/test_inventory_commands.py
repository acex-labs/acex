"""The asset, logical-node and ned commands, against a fake client."""

from unittest.mock import MagicMock

import pytest
from acex_cli import output
from acex_cli.commands import asset, logical_node, ned
from acex_client.resources.base import PaginatedResult
from acex_devkit.models.asset import AssetResponse
from acex_devkit.models.logical_node import LogicalNodeListResponse
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(output.console, "width", 200)
    fake = MagicMock()
    for module in (asset, logical_node, ned):
        monkeypatch.setattr(module, "get_sdk", lambda context: fake)
    return fake


def _invoke(app, *args: str):
    return runner.invoke(app, list(args), obj=MagicMock())


def test_asset_list_asks_the_inventory_and_shows_what_identifies_an_asset(sdk):
    asset_row = AssetResponse(
        id=1,
        vendor="cisco",
        os="cisco_iosxe",
        hardware_model="C9500",
        serial_number="SN-0001",
        ned_id="cisco-iosxe-cli",
    )
    sdk.inventory.assets.query.return_value = PaginatedResult([asset_row], 1, 100, 0)

    result = _invoke(asset.app, "list", "--vendor", "cisco")

    assert result.exit_code == 0
    sdk.inventory.assets.query.assert_called_once_with(limit=100, offset=0, vendor="cisco")
    assert "SN-0001" in result.output and "C9500" in result.output
    assert "created_by" not in result.output


def test_asset_show_asks_the_inventory_for_the_asset(sdk):
    sdk.inventory.assets.get.return_value = AssetResponse(
        id=7, vendor="cisco", os="cisco_iosxe", hardware_model="C9500", serial_number="SN-0007"
    )

    result = _invoke(asset.app, "show", "7")

    assert result.exit_code == 0
    sdk.inventory.assets.get.assert_called_once_with("7")
    assert "SN-0007" in result.output


def test_logical_node_list_asks_the_inventory(sdk):
    row = LogicalNodeListResponse(id=3, hostname="core-1", site="hq", role="core", sequence=1)
    sdk.inventory.logical_nodes.query.return_value = PaginatedResult([row], 1, 100, 0)

    result = _invoke(logical_node.app, "list", "--site", "hq")

    assert result.exit_code == 0
    sdk.inventory.logical_nodes.query.assert_called_once_with(limit=100, offset=0, site="hq")
    assert "core-1" in result.output
    assert "created_by" not in result.output


def test_ned_show_gives_the_ned_by_the_name_the_client_asks_for(sdk):
    sdk.neds.get.return_value = MagicMock(model_dump=lambda: {"name": "cisco-iosxe-cli", "version": "0.0.1"})

    result = _invoke(ned.app, "show", "cisco-iosxe-cli")

    assert result.exit_code == 0
    sdk.neds.get.assert_called_once_with(ned_id="cisco-iosxe-cli")
    assert "cisco-iosxe-cli" in result.output
