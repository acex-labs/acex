"""The node list's filters: several values for a field, whole values, and every filter narrowing together.

The real services run over SQLite, as in ``test_list_quick_search.py``; one test goes through the real router to
check that FastAPI reads a repeated query parameter as a list.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex.api.routers.node_instances import create_router
from acex.database import Connection, DatabaseManager
from acex.inventory.node_service import NodeService
from acex.inventory.region_assignment_manager import RegionAssignmentManager
from acex.inventory.region_service import RegionService
from acex.inventory.site_service import SiteService
from acex.models import Asset, LogicalNode, Node, Region, Site
from acex.models.collection_state import NodeCollectionState
from acex.models.regions import RegionAssignmentCreate, RegionBase
from acex.plugins.adaptors import RegionAdapter, SiteAdapter
from acex.plugins.adaptors.node_adapter import NodeAdapter
from acex.plugins.integrations.database import DatabasePlugin
from acex.search.match import as_list
from acex_devkit.models.node_response import AssetRefType, NodeAdminStatus, NodeProvisionStatus
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session


def run(coroutine):
    return asyncio.run(coroutine)


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = DatabaseManager(Connection(backend="sqlite", dbname="inventory.db"))
    db.create_tables()
    inventory = SimpleNamespace(db=db)
    inventory.sites = SiteService(SiteAdapter(DatabasePlugin(db, Site)), inventory=inventory)
    inventory.regions = RegionService(RegionAdapter(DatabasePlugin(db, Region)), inventory=inventory)
    inventory.region_assignment_manager = RegionAssignmentManager(db, inventory)

    def get_asset(asset_id):
        with Session(db.connection.engine) as session:
            return session.get(Asset, asset_id)

    inventory.assets = SimpleNamespace(adapter=SimpleNamespace(get=get_asset))
    inventory.nodes = NodeService(NodeAdapter(DatabasePlugin(db, Node)), inventory)
    return inventory


def add_node(inventory, hostname, site, role, vendor, os, admin=None, provision=None):
    with Session(inventory.db.connection.engine) as session:
        logical_node = LogicalNode(hostname=hostname, role=role, site=site, sequence=1)
        asset = Asset(vendor=vendor, hardware_model="M", serial_number=f"SN-{hostname}", os=os, os_version="1.0")
        session.add_all([logical_node, asset])
        session.flush()
        node = Node(
            asset_ref_id=asset.id, logical_node_id=logical_node.id, admin_status=admin, provision_status=provision
        )
        session.add(node)
        session.commit()
        return node.id


def names(result):
    return sorted(item.hostname for item in result.items)


@pytest.fixture
def nodes(inventory):
    """Four nodes. `hq` and `hq-2` are two sites, and `Oslo` is written with a capital."""
    add = lambda *a, **k: add_node(inventory, *a, **k)  # noqa: E731
    inventory.core_a = add(
        "core-a", "hq", "core", "cisco", "cisco_iosxe", NodeAdminStatus.active, NodeProvisionStatus.provisioned
    )
    inventory.edge_b = add(
        "edge-b", "hq-2", "edge", "juniper", "juniper_junos", NodeAdminStatus.planned, NodeProvisionStatus.failed
    )
    inventory.dist_c = add(
        "dist-c", "Oslo", "dist", "arista", "arista_eos", NodeAdminStatus.active, NodeProvisionStatus.provisioned
    )
    inventory.core_d = add(
        "core-d", "lund", "core", "cisco", "cisco_nxos", NodeAdminStatus.decommissioned, NodeProvisionStatus.failed
    )
    return inventory


@pytest.fixture
def regions(nodes):
    """`north` has hq and Oslo, `south` has lund; hq-2 is in no region."""
    for site in ("hq", "hq-2", "Oslo", "lund"):
        run(nodes.sites.create(Site(name=site)))
    for region in ("north", "south"):
        run(nodes.regions.create(RegionBase(name=region)))
    for region, site in (("north", "hq"), ("north", "Oslo"), ("south", "lund")):
        run(
            nodes.region_assignment_manager.create_assignment(
                RegionAssignmentCreate(region_name=region, site_name=site)
            )
        )
    return nodes


# ── as_list ────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        pytest.param(None, [], id="nothing"),
        pytest.param("hq", ["hq"], id="one value"),
        pytest.param(["hq", "lund"], ["hq", "lund"], id="several"),
        pytest.param([""], [], id="a blank one"),
        pytest.param("", [], id="a blank single value"),
        pytest.param(["hq", ""], ["hq"], id="a blank among others"),
    ],
)
def test_as_list_gives_the_values_that_a_filter_was_given(given, expected):
    assert as_list(given) == expected


# ── whole values, and several ──────────────────────────────────────────────────────────────────────────────────


def test_a_site_is_matched_as_a_whole_name_and_not_as_part_of_another(nodes):
    # A contains match would also list edge-b, whose site is hq-2.
    assert names(run(nodes.nodes.query(site="hq"))) == ["core-a"]
    assert names(run(nodes.nodes.query(site=["hq"]))) == ["core-a"]


def test_a_site_is_matched_ignoring_case(nodes):
    assert names(run(nodes.nodes.query(site="HQ"))) == ["core-a"]
    assert names(run(nodes.nodes.query(site="oslo"))) == ["dist-c"]


def test_a_node_in_any_of_several_sites_is_listed(nodes):
    assert names(run(nodes.nodes.query(site=["hq", "lund", "oslo"]))) == ["core-a", "core-d", "dist-c"]


def test_a_role_is_matched_as_a_whole_word_in_any_of_several(nodes):
    assert names(run(nodes.nodes.query(role="core"))) == ["core-a", "core-d"]
    assert names(run(nodes.nodes.query(role="cor"))) == []
    assert names(run(nodes.nodes.query(role=["edge", "DIST"]))) == ["dist-c", "edge-b"]


def test_a_vendor_is_matched_by_its_asset_and_any_of_several(nodes):
    assert names(run(nodes.nodes.query(vendor="cisco"))) == ["core-a", "core-d"]
    assert names(run(nodes.nodes.query(vendor="CISCO"))) == ["core-a", "core-d"]
    assert names(run(nodes.nodes.query(vendor=["juniper", "arista"]))) == ["dist-c", "edge-b"]


def test_an_os_is_matched_by_its_asset_and_any_of_several(nodes):
    assert names(run(nodes.nodes.query(os="cisco_nxos"))) == ["core-d"]
    assert names(run(nodes.nodes.query(os=["cisco_nxos", "arista_eos"]))) == ["core-d", "dist-c"]


def test_vendor_and_os_narrow_each_other(nodes):
    assert names(run(nodes.nodes.query(vendor="cisco", os="cisco_nxos"))) == ["core-d"]
    assert names(run(nodes.nodes.query(vendor="juniper", os="cisco_nxos"))) == []


def test_a_node_on_a_cluster_has_no_vendor_to_match(nodes):
    # asset_ref_id counts assets and clusters apart, so the cluster numbered like core-d's asset is not that asset.
    with Session(nodes.db.connection.engine) as session:
        node = session.get(Node, nodes.core_d)
        node.asset_ref_type = AssetRefType.asset_cluster
        session.add(node)
        session.commit()

    assert names(run(nodes.nodes.query(vendor="cisco"))) == ["core-a"]


def test_a_hostname_is_still_matched_as_part_of_the_name(nodes):
    assert names(run(nodes.nodes.query(hostname="ore"))) == ["core-a", "core-d"]


def test_several_statuses_are_any_of_them(nodes):
    assert names(run(nodes.nodes.query(admin_status=[NodeAdminStatus.planned, NodeAdminStatus.decommissioned]))) == [
        "core-d",
        "edge-b",
    ]
    assert names(run(nodes.nodes.query(provision_status=[NodeProvisionStatus.failed]))) == ["core-d", "edge-b"]
    assert names(run(nodes.nodes.query(admin_status=NodeAdminStatus.active))) == ["core-a", "dist-c"]  # one, as before


def test_several_collection_statuses_are_any_of_them(nodes):
    with Session(nodes.db.connection.engine) as session:
        session.add(NodeCollectionState(node_id=nodes.core_a, consecutive_failures=0))
        session.add(NodeCollectionState(node_id=nodes.edge_b, consecutive_failures=3))
        session.commit()

    assert names(run(nodes.nodes.query(collection_status=["ok"]))) == ["core-a"]
    assert names(run(nodes.nodes.query(collection_status=["ok", "failing"]))) == ["core-a", "edge-b"]
    assert names(run(nodes.nodes.query(collection_status=["failing", "unknown"]))) == ["core-d", "dist-c", "edge-b"]


# ── every filter narrows ───────────────────────────────────────────────────────────────────────────────────────


def test_filters_narrow_together(nodes):
    assert names(run(nodes.nodes.query(role="core", site=["hq", "hq-2"]))) == ["core-a"]
    assert names(run(nodes.nodes.query(role="core", admin_status=NodeAdminStatus.decommissioned))) == ["core-d"]
    assert names(run(nodes.nodes.query(vendor="cisco", provision_status=[NodeProvisionStatus.failed]))) == ["core-d"]


def test_q_narrows_together_with_the_filters(nodes):
    assert names(run(nodes.nodes.query(q="core"))) == ["core-a", "core-d"]
    assert names(run(nodes.nodes.query(q="core", site="hq"))) == ["core-a"]
    assert names(run(nodes.nodes.query(q="core", role="edge"))) == []


@pytest.mark.parametrize("blank", [[""], "", None])
def test_a_blank_value_is_no_filter(nodes, blank):
    result = run(nodes.nodes.query(site=blank, role=blank, vendor=blank, os=blank, region=blank))

    assert names(result) == ["core-a", "core-d", "dist-c", "edge-b"]


def test_the_total_counts_every_match_and_not_just_the_page(nodes):
    first = run(nodes.nodes.query(role="core", limit=1))

    assert first.total == 2
    assert len(first.items) == 1


# ── regions ────────────────────────────────────────────────────────────────────────────────────────────────────


def test_a_region_is_the_nodes_of_its_sites(regions):
    assert names(run(regions.nodes.query(region="north"))) == ["core-a", "dist-c"]
    assert names(run(regions.nodes.query(region="south"))) == ["core-d"]


def test_several_regions_are_the_nodes_of_any_of_them(regions):
    assert names(run(regions.nodes.query(region=["north", "south"]))) == ["core-a", "core-d", "dist-c"]


def test_a_region_and_a_site_narrow_each_other(regions):
    # The region used to replace the site filter, so a site outside it was listed all the same.
    assert names(run(regions.nodes.query(region="north", site="oslo"))) == ["dist-c"]
    assert names(run(regions.nodes.query(region="north", site=["hq", "lund"]))) == ["core-a"]
    assert names(run(regions.nodes.query(region="north", site="lund"))) == []
    assert names(run(regions.nodes.query(region="north", site="hq-2"))) == []  # in no region at all


def test_a_region_with_no_sites_lists_nothing(regions):
    run(regions.regions.create(RegionBase(name="empty")))

    assert run(regions.nodes.query(region="empty")).total == 0


# ── the values to filter on ────────────────────────────────────────────────────────────────────────────────────


def test_the_filter_options_are_the_values_that_nodes_have(nodes):
    # A logical node and an asset that no node uses do not give an option: picking it would list nothing.
    with Session(nodes.db.connection.engine) as session:
        session.add(LogicalNode(hostname="unused", role="spare", site="x", sequence=1))
        session.add(Asset(vendor="fortinet", hardware_model="M", serial_number="SN-spare", os="fortinet_fortios"))
        session.commit()

    options = run(nodes.nodes.filter_options())

    assert options.role == ["core", "dist", "edge"]
    assert options.vendor == ["arista", "cisco", "juniper"]
    assert options.os == ["arista_eos", "cisco_iosxe", "cisco_nxos", "juniper_junos"]


def test_there_are_no_filter_options_without_nodes(inventory):
    options = run(inventory.nodes.filter_options())

    assert (options.role, options.vendor, options.os) == ([], [], [])


# ── through the router ─────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def api(regions):
    engine = SimpleNamespace(
        inventory=SimpleNamespace(node_instances=regions.nodes), device_config_manager=SimpleNamespace()
    )
    app = FastAPI()
    app.include_router(create_router(engine))
    return TestClient(app)


NODES = "/api/v1/inventory/node_instances"


def hostnames(response):
    assert response.status_code == 200, response.text
    return sorted(item["hostname"] for item in response.json()["items"])


def test_a_repeated_query_parameter_is_a_list_of_values(api):
    assert hostnames(api.get(NODES, params={"site": ["hq", "lund"]})) == ["core-a", "core-d"]
    assert hostnames(api.get(NODES, params={"role": ["core", "edge"], "admin_status": ["active", "planned"]})) == [
        "core-a",
        "edge-b",
    ]
    assert hostnames(api.get(NODES, params={"region": ["north", "south"], "site": "oslo"})) == ["dist-c"]
    assert hostnames(api.get(NODES, params={"collection_status": ["unknown"]})) == [
        "core-a",
        "core-d",
        "dist-c",
        "edge-b",
    ]


def test_one_value_is_still_accepted(api):
    assert hostnames(api.get(NODES, params={"site": "hq"})) == ["core-a"]


def test_a_status_that_does_not_exist_is_refused(api):
    assert api.get(NODES, params={"admin_status": ["active", "sleeping"]}).status_code == 422


def test_the_filter_options_are_served_and_are_not_taken_for_a_node_id(api):
    response = api.get(f"{NODES}/filter_options")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "role": ["core", "dist", "edge"],
        "vendor": ["arista", "cisco", "juniper"],
        "os": ["arista_eos", "cisco_iosxe", "cisco_nxos", "juniper_junos"],
    }
