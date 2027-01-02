"""The node commands, against a fake client."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from acex_cli import output
from acex_cli.commands import node
from acex_client import AcexNotFoundError
from acex_client.resources.base import PaginatedResult
from acex_devkit.models import NodeListItem
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(output.console, "width", 200)
    fake = MagicMock()
    monkeypatch.setattr(node, "get_sdk", lambda context: fake)
    return fake


def _item(id: int, hostname: str) -> NodeListItem:
    return NodeListItem(
        id=id,
        hostname=hostname,
        site="hq",
        asset_ref_id=id,
        asset_ref_type="asset",
        logical_node_id=id,
        admin_status="active",
        provision_status="provisioned",
    )


def _found(sdk, *items: NodeListItem):
    sdk.inventory.node_instances.query.return_value = PaginatedResult(list(items), len(items), 100, 0)


def _connection(ip: str, primary: bool = True, connection_type: str = "ssh"):
    return SimpleNamespace(target_ip=ip, primary=primary, connection_type=connection_type)


def _node(*connections, id: int = 1):
    data = {"id": id, "logical_node": {"hostname": "core-1", "site": "hq"}, "asset": {"vendor": "cisco"}}
    return SimpleNamespace(
        id=id, logical_node_id=id, management_connections=list(connections), model_dump=lambda: dict(data)
    )


def _invoke(*args: str):
    return runner.invoke(node.app, list(args), obj=MagicMock())


def test_list_asks_the_inventory_for_nodes_with_the_filters(sdk):
    _found(sdk, _item(1, "core-1"), _item(2, "core-2"))

    result = _invoke("list", "--site", "hq", "--limit", "5")

    assert result.exit_code == 0
    sdk.inventory.node_instances.query.assert_called_once_with(limit=5, offset=0, site="hq")
    assert "core-1" in result.output and "core-2" in result.output


def test_show_takes_a_hostname_that_is_the_whole_name_before_those_that_only_contain_it(sdk):
    _found(sdk, _item(10, "core-10"), _item(1, "CORE-1"))
    sdk.inventory.node_instances.get.return_value = _node()

    result = _invoke("show", "core-1")

    assert result.exit_code == 0
    sdk.inventory.node_instances.get.assert_called_once_with(1)


def test_show_asks_which_node_when_the_hostname_matches_several(sdk):
    _found(sdk, _item(1, "core-1"), _item(2, "core-2"))

    result = _invoke("show", "core")

    assert result.exit_code == 1
    assert "Several nodes match 'core'" in result.output
    sdk.inventory.node_instances.get.assert_not_called()


def test_show_says_when_no_node_has_the_hostname(sdk):
    _found(sdk)

    result = _invoke("show", "nope")

    assert result.exit_code == 1
    assert "Node 'nope' not found." in result.output


def test_show_says_when_the_id_does_not_exist(sdk):
    sdk.inventory.node_instances.get.side_effect = AcexNotFoundError(404, "not found")

    result = _invoke("show", "42")

    assert result.exit_code == 1
    assert "Node '42' not found." in result.output
    sdk.inventory.node_instances.query.assert_not_called()


def test_show_gives_the_primary_management_connection(sdk):
    sdk.inventory.node_instances.get.return_value = _node(
        _connection("192.0.2.9", primary=False), _connection("192.0.2.1")
    )

    result = _invoke("show", "1")

    assert result.exit_code == 0
    assert "192.0.2.1" in result.output and "192.0.2.9" not in result.output
    assert "mgmt_connection_type" in result.output


def test_connect_runs_ssh_to_the_primary_connection(sdk, monkeypatch):
    ssh = MagicMock()
    monkeypatch.setattr(node.os, "execvp", ssh)
    sdk.inventory.node_instances.get.return_value = _node(
        _connection("192.0.2.9", primary=False), _connection("192.0.2.1")
    )

    _invoke("connect", "1", "--direct")

    ssh.assert_called_once_with("ssh", ["ssh", "--", "192.0.2.1"])


def test_connect_refuses_a_connection_that_is_not_ssh(sdk, monkeypatch):
    ssh = MagicMock()
    monkeypatch.setattr(node.os, "execvp", ssh)
    sdk.inventory.node_instances.get.return_value = _node(_connection("192.0.2.1", connection_type="telnet"))

    result = _invoke("connect", "1")

    assert result.exit_code == 1
    assert "Only SSH is supported" in result.output
    ssh.assert_not_called()


def test_connect_says_when_the_node_has_no_connection(sdk):
    sdk.inventory.node_instances.get.return_value = _node()

    result = _invoke("connect", "1")

    assert result.exit_code == 1
    assert "No management connection found" in result.output
