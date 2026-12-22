"""The filters of the node, site, logical node and asset lists: several values for a field, whole values, and every
filter narrowing together.

The real services run over SQLite, as in ``test_list_quick_search.py``. Most tests are a table with a row for each list
and field, so a behaviour is written down once; what only nodes have (the statuses, clusters, the page total) is tested
on its own. The last tests go through the real routers to check that FastAPI reads a repeated query parameter as a list
and that ``filter_options`` is not taken for an id.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex.api import auth
from acex.api.routers import assets as assets_router
from acex.api.routers import logical_nodes as logical_nodes_router
from acex.api.routers import node_instances as nodes_router
from acex.api.routers import sites as sites_router
from acex.database import Connection, DatabaseManager
from acex.inventory.asset_service import AssetService
from acex.inventory.logical_node_service import LogicalNodeService
from acex.inventory.node_service import NodeService
from acex.inventory.region_service import RegionService
from acex.inventory.site_service import SiteService
from acex.models import Asset, LogicalNode, Node, Region, Site
from acex.models.collection_state import NodeCollectionState
from acex.observability.agents import TelemetryAgentManager
from acex.placements import Placements
from acex.plugins.adaptors import RegionAdapter, SiteAdapter
from acex.plugins.adaptors.asset_adapter import AssetAdapter
from acex.plugins.adaptors.logical_node_adapter import LogicalNodeAdapter
from acex.plugins.adaptors.node_adapter import NodeAdapter
from acex.plugins.integrations.database import DatabasePlugin
from acex.search.match import as_list, distinct_values
from acex_devkit.models.node_response import AssetRefType, NodeAdminStatus, NodeProvisionStatus
from acex_devkit.models.region import RegionCreate
from acex_devkit.models.site import SiteCreate, SiteUpdate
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
    inventory.regions = RegionService(RegionAdapter(DatabasePlugin(db, Region)), db, inventory=inventory)
    inventory.placements = Placements(db)
    inventory.telemetry_agent_manager = TelemetryAgentManager(db)
    inventory.logical_nodes = LogicalNodeService(
        LogicalNodeAdapter(DatabasePlugin(db, LogicalNode)), config_compiler=None, integrations=None, db_manager=db
    )
    # ``query`` never touches the hardware model registry.
    inventory.assets = AssetService(AssetAdapter(DatabasePlugin(db, Asset)), hardware_models=SimpleNamespace())
    inventory.nodes = NodeService(NodeAdapter(DatabasePlugin(db, Node)), inventory)
    return inventory


def add_rows(inventory, *rows):
    with Session(inventory.db.connection.engine) as session:
        session.add_all(rows)
        session.commit()
        return [row.id for row in rows]


def add_node(inventory, hostname, site, role, vendor, os, admin, provision):
    """A node with its own logical node and asset."""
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


def add_sites(inventory, *names):
    """Sites by name; one another fixture of the same inventory made already is kept, as names are unique."""
    existing = {site.name for site in run(inventory.sites.query(limit=None)).items}
    for name in names:
        if name not in existing:
            run(inventory.sites.create(SiteCreate(name=name)))


def add_regions(inventory, regions):
    """`regions` maps a region to the sites placed in it; the sites must exist."""
    existing = {region.name for region in run(inventory.regions.query(limit=None)).items}
    for region, sites in regions.items():
        if region not in existing:
            run(inventory.regions.create(RegionCreate(name=region)))
        for site in run(inventory.sites.query(limit=None)).items:
            if site.name in sites:
                run(inventory.sites.update(site.id, SiteUpdate(region=region)))


# ── the data ──────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def nodes(inventory):
    """Four nodes. `hq` and `hq-2` are two sites, and `Oslo` is written with a capital."""
    add = lambda *args: add_node(inventory, *args)  # noqa: E731
    active, planned, decommissioned = NodeAdminStatus.active, NodeAdminStatus.planned, NodeAdminStatus.decommissioned
    provisioned, failed = NodeProvisionStatus.provisioned, NodeProvisionStatus.failed
    inventory.core_a = add("core-a", "hq", "core", "cisco", "cisco_iosxe", active, provisioned)
    inventory.edge_b = add("edge-b", "hq-2", "edge", "juniper", "juniper_junos", planned, failed)
    inventory.dist_c = add("dist-c", "Oslo", "dist", "arista", "arista_eos", active, provisioned)
    inventory.core_d = add("core-d", "lund", "core", "cisco", "cisco_nxos", decommissioned, failed)
    return inventory


@pytest.fixture
def nodes_in_regions(nodes):
    """`north` has hq and Oslo, `south` has lund; hq-2 is in no region."""
    add_sites(nodes, "hq", "hq-2", "Oslo", "lund")
    add_regions(nodes, {"north": ["hq", "Oslo"], "south": ["lund"]})
    return nodes


@pytest.fixture
def sites(inventory):
    """`kista` writes its city in lower case. `north` holds three sites, `south` one, and `hq-2` is in no region."""
    run(inventory.sites.create(SiteCreate(name="stockholm-hq", city="Stockholm", country="Sweden")))
    for name, city, country in (
        ("kista", "stockholm", "Sweden"),
        ("oslo-dc", "Oslo", "Norway"),
        ("bergen", "Bergen", "Norway"),
        ("paris", "Paris", "France"),
        ("hq-2", "Stockholm", "Sweden"),
    ):
        run(inventory.sites.create(SiteCreate(name=name, city=city, country=country)))
    add_regions(inventory, {"north": ["stockholm-hq", "oslo-dc", "bergen"], "south": ["paris"]})
    return inventory


@pytest.fixture
def logical_nodes(inventory):
    """The sites and roles of the nodes, with `Oslo` written with a capital, and `core-d` has a node."""
    add_sites(inventory, "hq", "hq-2", "Oslo", "lund")
    ids = add_rows(
        inventory,
        LogicalNode(hostname="core-a", role="core", site="hq", sequence=1),
        LogicalNode(hostname="edge-b", role="edge", site="hq-2", sequence=1),
        LogicalNode(hostname="dist-c", role="dist", site="Oslo", sequence=1),
        LogicalNode(hostname="core-d", role="core", site="lund", sequence=1),
    )
    # A node needs an asset. It repeats values the asset fixture has, so that the router tests, which fill one
    # inventory with all three fixtures, see the same assets and the same options as the asset tests do.
    asset_id = add_rows(
        inventory, Asset(vendor="cisco", hardware_model="EX4300", serial_number="SN-D", os="cisco_iosxe")
    )[0]
    add_rows(inventory, Node(asset_ref_id=asset_id, logical_node_id=ids[3]))
    add_regions(inventory, {"north": ["hq", "Oslo"], "south": ["lund"]})
    return inventory


@pytest.fixture
def assets(inventory):
    """`C9300` and `C9300-48P` are two models, and one asset has no driver."""
    cisco = {"vendor": "cisco", "os": "cisco_iosxe", "ned_id": "CiscoIOSCLIDriver"}
    juniper = {"vendor": "juniper", "os": "juniper_junos", "ned_id": "JuniperJunosCLIDriver"}
    ids = add_rows(
        inventory,
        Asset(hardware_model="C9300", serial_number="FOC1111", **cisco),
        Asset(hardware_model="C9300-48P", serial_number="FOC2222", **cisco),
        Asset(hardware_model="EX4300", serial_number="JN3333", **juniper),
        Asset(vendor="arista", hardware_model="DCS-7050", serial_number="AR4444", os="arista_eos"),
    )
    # A node needs a logical node, one at a site no other fixture has, for the reason given in `logical_nodes`.
    logical_node_id = add_rows(inventory, LogicalNode(hostname="ln", role="core", site="depot", sequence=1))[0]
    add_rows(inventory, Node(asset_ref_id=ids[0], logical_node_id=logical_node_id))
    return inventory


def sorted_names(result, field):
    return sorted(getattr(item, field) for item in result.items)


def node_names(inventory, **filters):
    return sorted_names(run(inventory.nodes.query(**filters)), "hostname")


def site_names(inventory, **filters):
    return sorted_names(run(inventory.sites.query(**filters)), "name")


def logical_node_names(inventory, **filters):
    return sorted_names(run(inventory.logical_nodes.query(**filters)), "hostname")


def serials(inventory, **filters):
    return sorted_names(run(inventory.assets.query(**filters)), "serial_number")


# ── one value or several, whole values ────────────────────────────────────────────────────────────────────────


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


@pytest.mark.parametrize(
    ("fixture", "names", "field", "whole", "other_case", "part", "expected"),
    [
        # `h` is a part of `hq-2` as much as of `hq`; a contains match would list edge-b too.
        ("nodes", node_names, "site", "hq", "HQ", "h", ["core-a"]),
        ("nodes", node_names, "role", "core", "CORE", "cor", ["core-a", "core-d"]),
        ("nodes", node_names, "vendor", "cisco", "CISCO", "cis", ["core-a", "core-d"]),
        # `cisco` is a part of both cisco os and the whole value of none.
        ("nodes", node_names, "os", "cisco_nxos", "CISCO_NXOS", "cisco", ["core-d"]),
        # `Stock` is a part of `Stockholm` and `stockholm`; a contains match would find them.
        ("sites", site_names, "city", "Stockholm", "STOCKHOLM", "Stock", ["hq-2", "kista", "stockholm-hq"]),
        ("sites", site_names, "country", "Norway", "norway", "Nor", ["bergen", "oslo-dc"]),
        ("logical_nodes", logical_node_names, "site", "hq", "HQ", "h", ["core-a"]),
        ("logical_nodes", logical_node_names, "role", "core", "CORE", "cor", ["core-a", "core-d"]),
        ("assets", serials, "vendor", "juniper", "JUNIPER", "jun", ["JN3333"]),
        ("assets", serials, "os", "cisco_iosxe", "CISCO_IOSXE", "cisco", ["FOC1111", "FOC2222"]),
        # `C9300` is the start of `C9300-48P` and still is not that model.
        ("assets", serials, "hardware_model", "C9300", "c9300", "C93", ["FOC1111"]),
        ("assets", serials, "ned_id", "CiscoIOSCLIDriver", "ciscoiosclidriver", "CiscoIOS", ["FOC1111", "FOC2222"]),
    ],
)
def test_a_filter_matches_the_whole_value_ignoring_case_and_not_a_part_of_it(
    request, fixture, names, field, whole, other_case, part, expected
):
    inventory = request.getfixturevalue(fixture)

    assert names(inventory, **{field: [whole]}) == expected
    assert names(inventory, **{field: [other_case]}) == expected
    assert names(inventory, **{field: [part]}) == []


@pytest.mark.parametrize(
    ("fixture", "names", "filters", "expected"),
    [
        # `Oslo` is written with a capital, and asked for without.
        ("nodes", node_names, {"site": ["hq", "lund", "oslo"]}, ["core-a", "core-d", "dist-c"]),
        ("nodes", node_names, {"role": ["edge", "DIST"]}, ["dist-c", "edge-b"]),
        ("nodes", node_names, {"vendor": ["juniper", "arista"]}, ["dist-c", "edge-b"]),
        ("nodes", node_names, {"os": ["cisco_nxos", "arista_eos"]}, ["core-d", "dist-c"]),
        (
            "nodes",
            node_names,
            {"admin_status": [NodeAdminStatus.planned, NodeAdminStatus.decommissioned]},
            ["core-d", "edge-b"],
        ),
        ("nodes", node_names, {"provision_status": [NodeProvisionStatus.failed]}, ["core-d", "edge-b"]),
        ("sites", site_names, {"city": ["Oslo", "Paris"]}, ["oslo-dc", "paris"]),
        ("sites", site_names, {"country": ["Norway", "France"]}, ["bergen", "oslo-dc", "paris"]),
        ("logical_nodes", logical_node_names, {"role": ["core", "edge"]}, ["core-a", "core-d", "edge-b"]),
        ("logical_nodes", logical_node_names, {"site": ["hq", "lund"]}, ["core-a", "core-d"]),
        ("assets", serials, {"vendor": ["juniper", "arista"]}, ["AR4444", "JN3333"]),
        ("assets", serials, {"hardware_model": ["C9300", "EX4300"]}, ["FOC1111", "JN3333"]),
        ("assets", serials, {"os": ["juniper_junos", "arista_eos"]}, ["AR4444", "JN3333"]),
        # One value, not in a list, as a caller had to give it before a filter took several.
        ("nodes", node_names, {"site": "hq"}, ["core-a"]),
        ("nodes", node_names, {"admin_status": NodeAdminStatus.active}, ["core-a", "dist-c"]),
        ("sites", site_names, {"country": "Norway"}, ["bergen", "oslo-dc"]),
        ("logical_nodes", logical_node_names, {"site": "hq"}, ["core-a"]),
        ("assets", serials, {"vendor": "juniper"}, ["JN3333"]),
    ],
)
def test_a_row_with_any_of_several_values_is_listed_and_one_value_is_still_accepted(
    request, fixture, names, filters, expected
):
    assert names(request.getfixturevalue(fixture), **filters) == expected


@pytest.mark.parametrize(
    ("fixture", "names", "filters", "total"),
    [
        ("nodes", node_names, {"site": [""], "role": [], "vendor": [""], "os": [], "region": [""]}, 4),
        ("sites", site_names, {"city": [""], "country": [], "region": [""]}, 6),
        ("logical_nodes", logical_node_names, {"site": [""], "role": [], "region": [""]}, 4),
        ("assets", serials, {"vendor": [""], "os": [], "hardware_model": [""], "ned_id": []}, 4),
    ],
)
def test_a_blank_value_is_no_filter(request, fixture, names, filters, total):
    assert len(names(request.getfixturevalue(fixture), **filters)) == total


@pytest.mark.parametrize(
    ("fixture", "names", "filters", "expected"),
    [
        ("nodes", node_names, {"role": ["core"], "site": ["hq", "hq-2"]}, ["core-a"]),
        ("nodes", node_names, {"role": ["core"], "admin_status": NodeAdminStatus.decommissioned}, ["core-d"]),
        ("nodes", node_names, {"vendor": ["cisco"], "provision_status": [NodeProvisionStatus.failed]}, ["core-d"]),
        ("nodes", node_names, {"vendor": ["cisco"], "os": ["cisco_nxos"]}, ["core-d"]),
        ("nodes", node_names, {"vendor": ["juniper"], "os": ["cisco_nxos"]}, []),
        ("nodes", node_names, {"q": "core"}, ["core-a", "core-d"]),
        ("nodes", node_names, {"q": "core", "site": ["hq"]}, ["core-a"]),
        ("nodes", node_names, {"q": "core", "role": ["edge"]}, []),
        ("sites", site_names, {"country": ["Sweden"], "city": ["Stockholm"], "q": "hq"}, ["hq-2", "stockholm-hq"]),
        ("sites", site_names, {"country": ["Norway"], "city": ["Paris"]}, []),
        ("logical_nodes", logical_node_names, {"role": ["core"], "site": ["lund"]}, ["core-d"]),
        ("logical_nodes", logical_node_names, {"role": ["core"], "site": ["Oslo"]}, []),
        ("logical_nodes", logical_node_names, {"role": ["core", "dist"], "q": "oslo"}, ["dist-c"]),
        ("logical_nodes", logical_node_names, {"role": ["core"], "hostname": "core-a"}, ["core-a"]),
        ("logical_nodes", logical_node_names, {"role": ["core"], "assigned": True}, ["core-d"]),
        ("logical_nodes", logical_node_names, {"role": ["core"], "assigned": False}, ["core-a"]),
        ("assets", serials, {"vendor": ["cisco"], "hardware_model": ["C9300-48P"]}, ["FOC2222"]),
        ("assets", serials, {"vendor": ["cisco"], "hardware_model": ["EX4300"]}, []),
        ("assets", serials, {"vendor": ["cisco", "juniper"], "q": "foc"}, ["FOC1111", "FOC2222"]),
        ("assets", serials, {"vendor": ["cisco", "juniper"], "q": "focus"}, []),
        ("assets", serials, {"vendor": ["cisco"], "assigned": True}, ["FOC1111"]),
        ("assets", serials, {"vendor": ["cisco"], "assigned": False}, ["FOC2222"]),
        # A name or a number is still found as a part of it.
        ("nodes", node_names, {"hostname": "ore"}, ["core-a", "core-d"]),
        ("assets", serials, {"serial_number": "FOC"}, ["FOC1111", "FOC2222"]),
    ],
)
def test_the_filters_of_a_list_narrow_each_other_and_q(request, fixture, names, filters, expected):
    assert names(request.getfixturevalue(fixture), **filters) == expected


# ── what only a list of nodes has ─────────────────────────────────────────────────────────────────────────────


def test_a_node_on_a_cluster_has_no_vendor_to_match(nodes):
    # asset_ref_id counts assets and clusters apart, so the cluster numbered like core-d's asset is not that asset.
    with Session(nodes.db.connection.engine) as session:
        node = session.get(Node, nodes.core_d)
        node.asset_ref_type = AssetRefType.asset_cluster
        session.add(node)
        session.commit()

    assert node_names(nodes, vendor=["cisco"]) == ["core-a"]


def test_several_collection_statuses_are_any_of_them(nodes):
    with Session(nodes.db.connection.engine) as session:
        session.add(NodeCollectionState(node_id=nodes.core_a, consecutive_failures=0))
        session.add(NodeCollectionState(node_id=nodes.edge_b, consecutive_failures=3))
        session.commit()

    assert node_names(nodes, collection_status=["ok"]) == ["core-a"]
    assert node_names(nodes, collection_status=["ok", "failing"]) == ["core-a", "edge-b"]
    assert node_names(nodes, collection_status=["failing", "unknown"]) == ["core-d", "dist-c", "edge-b"]


def test_the_total_counts_every_match_and_not_just_the_page(nodes):
    first = run(nodes.nodes.query(role=["core"], limit=1))

    assert first.total == 2
    assert len(first.items) == 1


def test_filtered_assets_can_still_be_sorted_and_paged(assets):
    result = run(assets.assets.query(vendor=["cisco", "juniper"], sort="serial_number", order="desc", limit=2))

    assert [a.serial_number for a in result.items] == ["JN3333", "FOC2222"]
    assert result.total == 3


# ── regions ───────────────────────────────────────────────────────────────────────────────────────────────────


class FixedPlacements(Placements):
    """`north` has hq and Oslo, `south` has lund."""

    def __init__(self):
        super().__init__(None)

    def site_names_in(self, region):
        return {"north": ["hq", "Oslo"], "south": ["lund"]}[region]


@pytest.mark.parametrize(
    ("regions", "sites", "expected"),
    [
        pytest.param([], [], None, id="neither allows every site"),
        pytest.param([], ["hq", "lund"], ["hq", "lund"], id="sites alone"),
        pytest.param(["north"], [], ["Oslo", "hq"], id="a region is its sites"),
        pytest.param(["north", "south"], [], ["Oslo", "hq", "lund"], id="several regions are all their sites"),
        pytest.param(["north"], ["oslo", "lund"], ["Oslo"], id="both: the sites in the region, ignoring case"),
        pytest.param(["north"], ["lund"], [], id="both: a site outside the region is not allowed"),
    ],
)
def test_a_region_and_sites_together_allow_the_sites_in_both(regions, sites, expected):
    assert FixedPlacements().allowed(regions, sites) == expected


@pytest.mark.parametrize(
    ("fixture", "names", "filters", "expected"),
    [
        ("nodes_in_regions", node_names, {"region": ["north"]}, ["core-a", "dist-c"]),
        ("nodes_in_regions", node_names, {"region": ["north", "south"]}, ["core-a", "core-d", "dist-c"]),
        # A region used to replace the site filter; now the node has to be at the site and the site in the region.
        ("nodes_in_regions", node_names, {"region": ["north"], "site": ["oslo", "lund"]}, ["dist-c"]),
        ("nodes_in_regions", node_names, {"region": ["north"], "site": ["lund"]}, []),
        ("nodes_in_regions", node_names, {"region": ["north"], "site": ["hq-2"]}, []),  # in no region at all
        ("sites", site_names, {"region": ["north"]}, ["bergen", "oslo-dc", "stockholm-hq"]),
        ("sites", site_names, {"region": ["north", "south"]}, ["bergen", "oslo-dc", "paris", "stockholm-hq"]),
        ("sites", site_names, {"region": ["north"], "country": ["Norway"]}, ["bergen", "oslo-dc"]),
        # `name` is a part of the name, and used to be dropped when a region was given.
        ("sites", site_names, {"region": ["north"], "name": "oslo"}, ["oslo-dc"]),
        ("sites", site_names, {"region": ["south"], "name": "oslo"}, []),
        ("logical_nodes", logical_node_names, {"region": ["north"]}, ["core-a", "dist-c"]),
        ("logical_nodes", logical_node_names, {"region": ["north", "south"]}, ["core-a", "core-d", "dist-c"]),
        ("logical_nodes", logical_node_names, {"region": ["north"], "site": ["oslo", "lund"]}, ["dist-c"]),
        ("logical_nodes", logical_node_names, {"region": ["south"], "site": ["hq"]}, []),
    ],
)
def test_a_region_is_its_sites_and_narrows_together_with_the_other_filters(request, fixture, names, filters, expected):
    assert names(request.getfixturevalue(fixture), **filters) == expected


@pytest.mark.parametrize(
    ("fixture", "names"),
    [("nodes_in_regions", node_names), ("sites", site_names), ("logical_nodes", logical_node_names)],
)
def test_a_region_with_no_sites_lists_nothing(request, fixture, names):
    inventory = request.getfixturevalue(fixture)
    run(inventory.regions.create(RegionCreate(name="empty")))

    assert names(inventory, region=["empty"]) == []


# ── the values to filter on ───────────────────────────────────────────────────────────────────────────────────


def test_the_node_filter_options_are_the_values_that_nodes_have(nodes):
    # A logical node and an asset that no node uses do not give an option: picking it would list nothing.
    add_rows(
        nodes,
        LogicalNode(hostname="unused", role="spare", site="x", sequence=1),
        Asset(vendor="fortinet", hardware_model="M", serial_number="SN-spare", os="fortinet_fortios"),
    )

    options = run(nodes.nodes.filter_options())

    assert options.role == ["core", "dist", "edge"]
    assert options.vendor == ["arista", "cisco", "juniper"]
    assert options.os == ["arista_eos", "cisco_iosxe", "cisco_nxos", "juniper_junos"]


def test_there_are_no_node_filter_options_without_nodes(inventory):
    options = run(inventory.nodes.filter_options())

    assert (options.role, options.vendor, options.os) == ([], [], [])


def test_no_values_are_offered_when_there_is_no_database():
    assert distinct_values(SimpleNamespace(), {"city": Site.city}) == {"city": []}


# ── through the routers ───────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def api(sites, logical_nodes, assets):
    """One client for the three routers, over the inventory all three fixtures filled."""
    engine = SimpleNamespace(inventory=assets)
    app = FastAPI()
    app.dependency_overrides[auth.get_current_user] = lambda: {}  # the routes' permissions are tested elsewhere
    for module in (sites_router, logical_nodes_router, assets_router):
        app.include_router(module.create_router(engine))
    return TestClient(app)


@pytest.fixture
def node_api(nodes_in_regions):
    """The node router has its own inventory: the node fixtures share sites and logical nodes with the others."""
    engine = SimpleNamespace(
        inventory=SimpleNamespace(node_instances=nodes_in_regions.nodes), device_config_manager=SimpleNamespace()
    )
    app = FastAPI()
    app.dependency_overrides[auth.get_current_user] = lambda: {}  # the routes' permissions are tested elsewhere
    app.include_router(nodes_router.create_router(engine))
    return TestClient(app)


BASE = "/api/v1/inventory"


@pytest.mark.parametrize(
    ("client", "path", "params", "field", "expected"),
    [
        ("node_api", "node_instances", {"site": ["hq", "lund"]}, "hostname", ["core-a", "core-d"]),
        (
            "node_api",
            "node_instances",
            {"role": ["core", "edge"], "admin_status": ["active", "planned"]},
            "hostname",
            ["core-a", "edge-b"],
        ),
        (
            "node_api",
            "node_instances",
            {"region": ["north", "south"], "site": "oslo"},
            "hostname",
            ["dist-c"],
        ),
        (
            "node_api",
            "node_instances",
            {"collection_status": ["unknown"]},
            "hostname",
            ["core-a", "core-d", "dist-c", "edge-b"],
        ),
        ("api", "sites", {"country": ["Norway", "France"]}, "name", ["bergen", "oslo-dc", "paris"]),
        ("api", "sites", {"region": ["north", "south"], "city": "Paris"}, "name", ["paris"]),
        ("api", "logical_nodes", {"site": ["hq", "lund"]}, "hostname", ["core-a", "core-d"]),
        ("api", "logical_nodes", {"role": ["core", "edge"], "assigned": "false"}, "hostname", ["core-a", "edge-b"]),
        ("api", "assets", {"vendor": ["juniper", "arista"]}, "serial_number", ["AR4444", "JN3333"]),
        ("api", "assets", {"hardware_model": "C9300", "os": ["cisco_iosxe"]}, "serial_number", ["FOC1111"]),
    ],
)
def test_a_repeated_query_parameter_is_a_list_of_values(request, client, path, params, field, expected):
    response = request.getfixturevalue(client).get(f"{BASE}/{path}", params=params)

    assert response.status_code == 200, response.text
    assert sorted(item[field] for item in response.json()["items"]) == expected


def test_a_status_that_does_not_exist_is_refused(node_api):
    assert node_api.get(f"{BASE}/node_instances", params={"admin_status": ["active", "sleeping"]}).status_code == 422


@pytest.mark.parametrize(
    ("client", "path", "expected"),
    [
        (
            "node_api",
            "node_instances",
            {
                "role": ["core", "dist", "edge"],
                "vendor": ["arista", "cisco", "juniper"],
                "os": ["arista_eos", "cisco_iosxe", "cisco_nxos", "juniper_junos"],
            },
        ),
        # `stockholm` and `Stockholm` are one city to the filter, so it is offered once.
        (
            "api",
            "sites",
            {"country": ["France", "Norway", "Sweden"], "city": ["Bergen", "Oslo", "Paris", "Stockholm"]},
        ),
        ("api", "logical_nodes", {"role": ["core", "dist", "edge"]}),
        (
            # An asset with no driver adds nothing to the drivers.
            "api",
            "assets",
            {
                "vendor": ["arista", "cisco", "juniper"],
                "os": ["arista_eos", "cisco_iosxe", "juniper_junos"],
                "hardware_model": ["C9300", "C9300-48P", "DCS-7050", "EX4300"],
                "ned_id": ["CiscoIOSCLIDriver", "JuniperJunosCLIDriver"],
            },
        ),
    ],
)
def test_the_filter_options_are_served_and_are_not_taken_for_an_id(request, client, path, expected):
    response = request.getfixturevalue(client).get(f"{BASE}/{path}/filter_options")

    assert response.status_code == 200, response.text
    assert response.json() == expected
