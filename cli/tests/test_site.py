"""The site commands, against a fake client."""

import json
from unittest.mock import MagicMock

import pytest
from acex_cli import output
from acex_cli.commands import site
from acex_client import AcexNotFoundError
from acex_client.resources.base import PaginatedResult
from acex_devkit.models import NodeListItem
from acex_devkit.models.compliance import (
    ComplianceOverview,
    ComplianceSummary,
    ConfigurationComplianceSummary,
    SoftwareComplianceSummary,
)
from acex_devkit.models.site import SiteResponse
from typer.testing import CliRunner

runner = CliRunner()


@pytest.fixture
def sdk(monkeypatch):
    monkeypatch.setattr(output.console, "width", 200)
    fake = MagicMock()
    monkeypatch.setattr(site, "get_sdk", lambda context: fake)
    return fake


def _site(id: int, name: str, region: str | None = "EMEA") -> SiteResponse:
    return SiteResponse(id=id, name=name, display_name=name.title(), city="Oslo", country="Norway", region=region)


def _page(*items, total: int | None = None, limit: int = 100, offset: int = 0) -> PaginatedResult:
    return PaginatedResult(list(items), len(items) if total is None else total, limit, offset)


def _node(id: int, hostname: str) -> NodeListItem:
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


def _invoke(*args: str):
    return runner.invoke(site.app, list(args), obj=MagicMock())


def test_list_asks_the_inventory_with_the_filters_and_repeated_regions(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(1, "hq"), _site(2, "dc1"))

    result = _invoke("list", "--region", "EMEA", "--region", "APAC", "--city", "Oslo", "-s", "dc", "--limit", "5")

    assert result.exit_code == 0
    sdk.inventory.sites.query.assert_called_once_with(
        limit=5,
        offset=0,
        name=None,
        region=["EMEA", "APAC"],
        availability_zone=None,
        city=["Oslo"],
        country=None,
        q="dc",
    )
    assert "hq" in result.output and "dc1" in result.output


def test_show_takes_a_name_that_is_the_whole_name_before_those_that_only_contain_it(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(2, "hq-2"), _site(1, "HQ"))
    sdk.inventory.node_instances.query.return_value = _page(_node(1, "hq-core-1"))

    result = _invoke("show", "hq")

    assert result.exit_code == 0
    sdk.inventory.node_instances.query.assert_called_once_with(site="HQ", limit=500)
    assert "Nodes at HQ" in result.output and "hq-core-1" in result.output


def test_show_asks_which_site_when_the_name_matches_several(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(1, "hq-1"), _site(2, "hq-2"))

    result = _invoke("show", "hq")

    assert result.exit_code == 1
    assert "Several sites match 'hq'" in result.output
    sdk.inventory.node_instances.query.assert_not_called()


def test_show_says_when_no_site_has_the_name(sdk):
    sdk.inventory.sites.query.return_value = _page()

    result = _invoke("show", "nope")

    assert result.exit_code == 1
    assert "Site 'nope' not found." in result.output


def test_show_says_when_the_id_does_not_exist(sdk):
    sdk.inventory.sites.get.side_effect = AcexNotFoundError(404, "not found")

    result = _invoke("show", "42")

    assert result.exit_code == 1
    assert "Site '42' not found." in result.output


def test_show_in_json_gives_the_site_alone(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(1, "hq"))

    result = _invoke("show", "hq", "--format", "json")

    assert result.exit_code == 0
    assert json.loads(result.output)["name"] == "hq"
    sdk.inventory.node_instances.query.assert_not_called()


def _summary(nodes: int, not_collected: int, config: float | None, assets: int, software: float | None):
    return ComplianceSummary(
        configuration=ConfigurationComplianceSummary(
            nodes_total=nodes, nodes_not_collected=not_collected, compliance_percentage=config
        ),
        software=SoftwareComplianceSummary(assets_total=assets, compliance_percentage=software),
    )


def test_overview_lists_every_site_also_one_without_nodes(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(2, "hq"), _site(1, "dc1", region="APAC"))
    sdk.compliance.overview.return_value = ComplianceOverview(sites={"hq": _summary(7, 2, 83.333, 9, 50.0)})

    result = _invoke("overview", "--format", "csv")

    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "site,region,nodes,not_collected,config_compliance,assets,software_compliance",
        "dc1,APAC,0,0,,0,",
        "hq,EMEA,7,2,83.3,9,50.0",
    ]


def test_overview_for_a_region_asks_for_that_region_and_its_sites_only(sdk):
    sdk.inventory.sites.query.return_value = _page(_site(1, "hq"))
    sdk.compliance.region.return_value = ComplianceOverview(sites={"hq": _summary(1, 0, 100.0, 1, None)})

    result = _invoke("overview", "--region", "EMEA", "--format", "csv")

    assert result.exit_code == 0
    sdk.compliance.region.assert_called_once_with(region_name="EMEA")
    sdk.compliance.overview.assert_not_called()
    assert sdk.inventory.sites.query.call_args.kwargs["region"] == ["EMEA"]


def test_overview_reads_every_page_of_sites(sdk):
    first = _page(*(_site(i, f"s{i:03}") for i in range(100)), total=130)
    second = _page(*(_site(i, f"s{i:03}") for i in range(100, 130)), total=130, offset=100)
    sdk.inventory.sites.query.side_effect = [first, second]
    sdk.compliance.overview.return_value = ComplianceOverview()

    result = _invoke("overview", "--format", "csv")

    assert len(result.output.splitlines()) == 131
    assert [call.kwargs["offset"] for call in sdk.inventory.sites.query.call_args_list] == [0, 100]
