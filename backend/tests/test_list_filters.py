"""The filters of the site, logical node and asset lists: several values for a field, whole values, and every filter
narrowing together. The node list has the same filters, tested in ``test_node_filters.py``.

The real services run over SQLite, as in ``test_list_quick_search.py``; the last tests go through the real routers to
check that FastAPI reads a repeated query parameter as a list and that ``filter_options`` is not taken for an id.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex.api.routers import assets as assets_router
from acex.api.routers import logical_nodes as logical_nodes_router
from acex.api.routers import sites as sites_router
from acex.database import Connection, DatabaseManager
from acex.inventory.asset_service import AssetService
from acex.inventory.logical_node_service import LogicalNodeService
from acex.inventory.region_assignment_manager import RegionAssignmentManager, site_names_allowed
from acex.inventory.region_service import RegionService
from acex.inventory.site_service import SiteService
from acex.models import Asset, LogicalNode, Node, Region, Site
from acex.models.regions import RegionAssignmentCreate, RegionBase
from acex.plugins.adaptors import RegionAdapter, SiteAdapter
from acex.plugins.adaptors.asset_adapter import AssetAdapter
from acex.plugins.adaptors.logical_node_adapter import LogicalNodeAdapter
from acex.plugins.integrations.database import DatabasePlugin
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
    inventory.logical_nodes = LogicalNodeService(
        LogicalNodeAdapter(DatabasePlugin(db, LogicalNode)), config_compiler=None, integrations=None, db_manager=db
    )
    # ``query`` never touches the hardware model registry.
    inventory.assets = AssetService(AssetAdapter(DatabasePlugin(db, Asset)), hardware_models=SimpleNamespace())
    return inventory


def add_rows(inventory, *rows):
    with Session(inventory.db.connection.engine) as session:
        session.add_all(rows)
        session.commit()
        return [row.id for row in rows]


def add_regions(inventory, regions):
    """`regions` maps a region to the sites it holds; the sites must exist."""
    for region, sites in regions.items():
        run(inventory.regions.create(RegionBase(name=region)))
        for site in sites:
            run(
                inventory.region_assignment_manager.create_assignment(
                    RegionAssignmentCreate(region_name=region, site_name=site)
                )
            )


def sorted_names(result, field):
    return sorted(getattr(item, field) for item in result.items)


# ── the rule for a region and a site together ─────────────────────────────────────────────────────────────────


def test_no_region_and_no_site_allows_every_site():
    assert site_names_allowed(lambda region: [], [], []) is None


def test_sites_alone_are_the_sites_allowed_and_a_region_alone_is_its_sites():
    in_region = {"north": ["hq", "Oslo"], "south": ["lund"]}.__getitem__

    assert site_names_allowed(in_region, [], ["hq", "lund"]) == ["hq", "lund"]
    assert site_names_allowed(in_region, ["north"], []) == ["Oslo", "hq"]
    assert site_names_allowed(in_region, ["north", "south"], []) == ["Oslo", "hq", "lund"]


def test_a_region_and_sites_together_allow_the_sites_in_both_ignoring_case():
    in_region = {"north": ["hq", "Oslo"]}.__getitem__

    assert site_names_allowed(in_region, ["north"], ["oslo", "lund"]) == ["Oslo"]
    assert site_names_allowed(in_region, ["north"], ["lund"]) == []


# ── sites ──────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def sites(inventory):
    """`kista` writes its city in lower case. `north` holds three sites, `south` one, and `hq-2` is in no region."""
    run(inventory.sites.create(Site(name="stockholm-hq", city="Stockholm", country="Sweden")))
    for name, city, country in (
        ("kista", "stockholm", "Sweden"),
        ("oslo-dc", "Oslo", "Norway"),
        ("bergen", "Bergen", "Norway"),
        ("paris", "Paris", "France"),
        ("hq-2", "Stockholm", "Sweden"),
    ):
        run(inventory.sites.create(Site(name=name, city=city, country=country)))
    add_regions(inventory, {"north": ["stockholm-hq", "oslo-dc", "bergen"], "south": ["paris"]})
    return inventory


def site_names(inventory, **filters):
    return sorted_names(run(inventory.sites.query(**filters)), "name")


def test_a_city_matches_the_whole_name_ignoring_case(sites):
    assert site_names(sites, city=["Stockholm"]) == ["hq-2", "kista", "stockholm-hq"]
    assert site_names(sites, city=["oslo"]) == ["oslo-dc"]


def test_a_part_of_a_city_or_a_country_finds_nothing(sites):
    assert site_names(sites, city=["Stock"]) == []
    assert site_names(sites, country=["Nor"]) == []


def test_a_site_in_any_of_several_cities_or_countries_is_listed(sites):
    assert site_names(sites, city=["Oslo", "Paris"]) == ["oslo-dc", "paris"]
    assert site_names(sites, country=["Norway", "France"]) == ["bergen", "oslo-dc", "paris"]


def test_a_single_value_is_still_accepted(sites):
    assert site_names(sites, country="Norway") == ["bergen", "oslo-dc"]


def test_blank_values_are_no_filter(sites):
    assert len(site_names(sites, city=[""], country=[])) == 6


def test_the_filters_of_a_site_narrow_each_other_and_q(sites):
    assert site_names(sites, country=["Sweden"], city=["Stockholm"], q="hq") == ["hq-2", "stockholm-hq"]
    assert site_names(sites, country=["Norway"], city=["Paris"]) == []


def test_a_region_is_its_sites_and_several_regions_are_all_of_them(sites):
    assert site_names(sites, region=["north"]) == ["bergen", "oslo-dc", "stockholm-hq"]
    assert site_names(sites, region=["north", "south"]) == ["bergen", "oslo-dc", "paris", "stockholm-hq"]


def test_a_region_and_the_other_filters_narrow_each_other(sites):
    assert site_names(sites, region=["north"], country=["Norway"]) == ["bergen", "oslo-dc"]
    # `name` is a part of the name, and used to be dropped when a region was given.
    assert site_names(sites, region=["north"], name="oslo") == ["oslo-dc"]
    assert site_names(sites, region=["south"], name="oslo") == []


def test_a_region_with_no_sites_lists_nothing(sites):
    run(sites.regions.create(RegionBase(name="empty")))

    assert site_names(sites, region=["empty"]) == []


def test_the_site_filter_options_are_the_countries_and_cities_sites_have(sites):
    options = run(sites.sites.filter_options())

    assert options.country == ["France", "Norway", "Sweden"]
    # `stockholm` and `Stockholm` are one city to the filter, so it is offered once.
    assert options.city == ["Bergen", "Oslo", "Paris", "Stockholm"]


def test_there_are_no_filter_options_without_sites(inventory):
    options = run(inventory.sites.filter_options())

    assert (options.country, options.city) == ([], [])


# ── logical nodes ──────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def logical_nodes(inventory):
    """`hq` and `hq-2` are two sites, `Oslo` is written with a capital, and `core-d` has a node."""
    for name in ("hq", "hq-2", "Oslo", "lund"):
        run(inventory.sites.create(Site(name=name)))
    rows = [
        LogicalNode(hostname="core-a", role="core", site="hq", sequence=1),
        LogicalNode(hostname="edge-b", role="edge", site="hq-2", sequence=1),
        LogicalNode(hostname="dist-c", role="dist", site="Oslo", sequence=1),
        LogicalNode(hostname="core-d", role="core", site="lund", sequence=1),
    ]
    ids = add_rows(inventory, *rows)
    # A node needs an asset. It repeats values the asset fixture has, so that the router tests, which fill one
    # inventory with all three fixtures, see the same assets and the same options as the asset tests do.
    asset_id = add_rows(
        inventory, Asset(vendor="cisco", hardware_model="EX4300", serial_number="SN-D", os="cisco_iosxe")
    )[0]
    add_rows(inventory, Node(asset_ref_id=asset_id, logical_node_id=ids[3]))
    add_regions(inventory, {"north": ["hq", "Oslo"], "south": ["lund"]})
    return inventory


def logical_node_names(inventory, **filters):
    return sorted_names(run(inventory.logical_nodes.query(**filters)), "hostname")


def test_a_logical_nodes_site_matches_the_whole_name_and_not_a_part_of_another(logical_nodes):
    assert logical_node_names(logical_nodes, site=["hq"]) == ["core-a"]
    assert logical_node_names(logical_nodes, site=["hq-2"]) == ["edge-b"]
    assert logical_node_names(logical_nodes, site=["h"]) == []


def test_a_logical_nodes_site_and_role_ignore_case(logical_nodes):
    assert logical_node_names(logical_nodes, site=["oslo"]) == ["dist-c"]
    assert logical_node_names(logical_nodes, role=["CORE"]) == ["core-a", "core-d"]


def test_a_part_of_a_role_finds_nothing(logical_nodes):
    assert logical_node_names(logical_nodes, role=["cor"]) == []


def test_a_logical_node_with_any_of_several_roles_or_sites_is_listed(logical_nodes):
    assert logical_node_names(logical_nodes, role=["core", "edge"]) == ["core-a", "core-d", "edge-b"]
    assert logical_node_names(logical_nodes, site=["hq", "lund"]) == ["core-a", "core-d"]


def test_a_single_value_is_still_accepted_by_a_logical_node_list(logical_nodes):
    assert logical_node_names(logical_nodes, site="hq") == ["core-a"]
    assert logical_node_names(logical_nodes, role="edge") == ["edge-b"]


def test_the_filters_of_a_logical_node_narrow_each_other_and_q(logical_nodes):
    assert logical_node_names(logical_nodes, role=["core"], site=["lund"]) == ["core-d"]
    assert logical_node_names(logical_nodes, role=["core"], site=["Oslo"]) == []
    assert logical_node_names(logical_nodes, role=["core", "dist"], q="oslo") == ["dist-c"]
    assert logical_node_names(logical_nodes, role=["core"], hostname="core-a") == ["core-a"]
    assert logical_node_names(logical_nodes, role=["core"], assigned=True) == ["core-d"]
    assert logical_node_names(logical_nodes, role=["core"], assigned=False) == ["core-a"]


def test_a_regions_logical_nodes_are_those_at_its_sites(logical_nodes):
    assert logical_node_names(logical_nodes, region=["north"]) == ["core-a", "dist-c"]
    assert logical_node_names(logical_nodes, region=["north", "south"]) == ["core-a", "core-d", "dist-c"]


def test_a_region_and_a_site_narrow_each_other_for_logical_nodes(logical_nodes):
    # A region used to replace the site filter; now the node has to be at the site and the site in the region.
    assert logical_node_names(logical_nodes, region=["north"], site=["oslo", "lund"]) == ["dist-c"]
    assert logical_node_names(logical_nodes, region=["south"], site=["hq"]) == []


def test_a_region_with_no_sites_lists_no_logical_nodes(logical_nodes):
    run(logical_nodes.regions.create(RegionBase(name="empty")))

    assert logical_node_names(logical_nodes, region=["empty"]) == []


def test_the_logical_node_filter_options_are_the_roles_logical_nodes_have(logical_nodes):
    assert run(logical_nodes.logical_nodes.filter_options()).role == ["core", "dist", "edge"]


# ── assets ─────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def assets(inventory):
    """`C9300` and `C9300-48P` are two models, and one asset has no driver."""
    ids = add_rows(
        inventory,
        Asset(
            vendor="cisco",
            hardware_model="C9300",
            serial_number="FOC1111",
            os="cisco_iosxe",
            ned_id="CiscoIOSCLIDriver",
        ),
        Asset(
            vendor="cisco",
            hardware_model="C9300-48P",
            serial_number="FOC2222",
            os="cisco_iosxe",
            ned_id="CiscoIOSCLIDriver",
        ),
        Asset(
            vendor="juniper",
            hardware_model="EX4300",
            serial_number="JN3333",
            os="juniper_junos",
            ned_id="JuniperJunosCLIDriver",
        ),
        Asset(vendor="arista", hardware_model="DCS-7050", serial_number="AR4444", os="arista_eos"),
    )
    inventory.asset_ids = dict(zip(("c9300", "c9300_48p", "ex4300", "dcs7050"), ids, strict=True))
    # A node needs a logical node, one at a site no other fixture has, for the reason given in `logical_nodes`.
    logical_node_id = add_rows(inventory, LogicalNode(hostname="ln", role="core", site="depot", sequence=1))[0]
    add_rows(inventory, Node(asset_ref_id=ids[0], logical_node_id=logical_node_id))
    return inventory


def serials(inventory, **filters):
    return sorted_names(run(inventory.assets.query(**filters)), "serial_number")


def test_an_assets_model_matches_the_whole_name_and_not_a_part_of_another(assets):
    assert serials(assets, hardware_model=["C9300"]) == ["FOC1111"]
    assert serials(assets, hardware_model=["c9300-48p"]) == ["FOC2222"]
    assert serials(assets, hardware_model=["C93"]) == []


def test_vendor_os_and_driver_match_whole_values_ignoring_case(assets):
    assert serials(assets, vendor=["JUNIPER"]) == ["JN3333"]
    assert serials(assets, vendor=["cis"]) == []
    assert serials(assets, os=["cisco_iosxe"]) == ["FOC1111", "FOC2222"]
    assert serials(assets, os=["cisco"]) == []
    assert serials(assets, ned_id=["ciscoioscli"]) == []
    assert serials(assets, ned_id=["ciscoioscLIdriver"]) == ["FOC1111", "FOC2222"]


def test_an_asset_with_any_of_several_values_is_listed(assets):
    assert serials(assets, vendor=["juniper", "arista"]) == ["AR4444", "JN3333"]
    assert serials(assets, hardware_model=["C9300", "EX4300"]) == ["FOC1111", "JN3333"]
    assert serials(assets, os=["juniper_junos", "arista_eos"]) == ["AR4444", "JN3333"]


def test_a_single_value_is_still_accepted_by_the_asset_list(assets):
    assert serials(assets, vendor="juniper") == ["JN3333"]
    assert serials(assets, os="arista_eos") == ["AR4444"]


def test_a_serial_number_is_still_matched_as_a_part_of_it(assets):
    assert serials(assets, serial_number="FOC") == ["FOC1111", "FOC2222"]


def test_the_filters_of_an_asset_narrow_each_other_q_and_assigned(assets):
    assert serials(assets, vendor=["cisco"], hardware_model=["C9300-48P"]) == ["FOC2222"]
    assert serials(assets, vendor=["cisco"], hardware_model=["EX4300"]) == []
    assert serials(assets, vendor=["cisco", "juniper"], q="focus") == []
    assert serials(assets, vendor=["cisco", "juniper"], q="foc") == ["FOC1111", "FOC2222"]
    assert serials(assets, vendor=["cisco"], assigned=True) == ["FOC1111"]
    assert serials(assets, vendor=["cisco"], assigned=False) == ["FOC2222"]


def test_filtered_assets_can_still_be_sorted_and_paged(assets):
    result = run(assets.assets.query(vendor=["cisco", "juniper"], sort="serial_number", order="desc", limit=2))

    assert [a.serial_number for a in result.items] == ["JN3333", "FOC2222"]
    assert result.total == 3


def test_the_asset_filter_options_are_the_values_assets_have(assets):
    options = run(assets.assets.filter_options())

    assert options.vendor == ["arista", "cisco", "juniper"]
    assert options.os == ["arista_eos", "cisco_iosxe", "juniper_junos"]
    assert options.hardware_model == ["C9300", "C9300-48P", "DCS-7050", "EX4300"]
    # An asset with no driver adds nothing.
    assert options.ned_id == ["CiscoIOSCLIDriver", "JuniperJunosCLIDriver"]


# ── through the routers ────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def api(sites, logical_nodes, assets):
    """One client for the three routers, over the inventory all three fixtures filled."""
    engine = SimpleNamespace(inventory=assets)
    app = FastAPI()
    for module in (sites_router, logical_nodes_router, assets_router):
        app.include_router(module.create_router(engine))
    return TestClient(app)


BASE = "/api/v1/inventory"


def listed(response, field):
    assert response.status_code == 200, response.text
    return sorted(item[field] for item in response.json()["items"])


def test_a_repeated_query_parameter_is_a_list_on_the_site_list(api):
    assert listed(api.get(f"{BASE}/sites", params={"country": ["Norway", "France"]}), "name") == [
        "bergen",
        "oslo-dc",
        "paris",
    ]
    assert listed(api.get(f"{BASE}/sites", params={"region": ["north", "south"], "city": "Paris"}), "name") == ["paris"]


def test_a_repeated_query_parameter_is_a_list_on_the_logical_node_list(api):
    assert listed(api.get(f"{BASE}/logical_nodes", params={"site": ["hq", "lund"]}), "hostname") == [
        "core-a",
        "core-d",
    ]
    assert listed(
        api.get(f"{BASE}/logical_nodes", params={"role": ["core", "edge"], "assigned": "false"}), "hostname"
    ) == [
        "core-a",
        "edge-b",
    ]


def test_a_repeated_query_parameter_is_a_list_on_the_asset_list(api):
    assert listed(api.get(f"{BASE}/assets", params={"vendor": ["juniper", "arista"]}), "serial_number") == [
        "AR4444",
        "JN3333",
    ]
    assert listed(
        api.get(f"{BASE}/assets", params={"hardware_model": "C9300", "os": ["cisco_iosxe"]}), "serial_number"
    ) == ["FOC1111"]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        pytest.param(
            "sites",
            {"country": ["France", "Norway", "Sweden"], "city": ["Bergen", "Oslo", "Paris", "Stockholm"]},
            id="sites",
        ),
        pytest.param("logical_nodes", {"role": ["core", "dist", "edge"]}, id="logical nodes"),
        pytest.param(
            "assets",
            {
                "vendor": ["arista", "cisco", "juniper"],
                "os": ["arista_eos", "cisco_iosxe", "juniper_junos"],
                "hardware_model": ["C9300", "C9300-48P", "DCS-7050", "EX4300"],
                "ned_id": ["CiscoIOSCLIDriver", "JuniperJunosCLIDriver"],
            },
            id="assets",
        ),
    ],
)
def test_the_filter_options_are_served_and_are_not_taken_for_an_id(api, path, expected):
    response = api.get(f"{BASE}/{path}/filter_options")

    assert response.status_code == 200, response.text
    assert response.json() == expected
