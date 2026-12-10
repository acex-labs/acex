"""Regions, availability zones and where sites are placed.

A site is placed in nothing, in a region, or in an availability zone of one; its region is its own or its zone's.
These tests run the real region, zone, site, node and logical node services over SQLite, with names that overlap: the
`name` filter of the inventory is a pattern (`ilike '%name%'`), and a `region` filter on a list means the region
itself when it is given a whole region name, and every region that has it in its name otherwise.
"""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from acex.database import Connection, DatabaseManager
from acex.inventory.availability_zone_service import AvailabilityZoneService
from acex.inventory.logical_node_service import LogicalNodeService
from acex.inventory.node_service import NodeService
from acex.inventory.region_service import RegionService
from acex.inventory.site_service import SiteService
from acex.models import Asset, AvailabilityZone, LogicalNode, Node, Region, Site
from acex.placements import Placements
from acex.plugins.adaptors import AvailabilityZoneAdapter, RegionAdapter, SiteAdapter
from acex.plugins.adaptors.logical_node_adapter import LogicalNodeAdapter
from acex.plugins.adaptors.node_adapter import NodeAdapter
from acex.plugins.integrations.database import DatabasePlugin
from acex_devkit.models.availability_zone import AvailabilityZoneCreate, AvailabilityZoneUpdate
from acex_devkit.models.region import RegionCreate, RegionUpdate
from acex_devkit.models.site import SiteCreate, SiteUpdate
from fastapi import HTTPException
from pydantic import ValidationError
from sqlmodel import Session


def run(coroutine):
    return asyncio.run(coroutine)


class RecordingTelemetry:
    """Records the nodes whose telemetry agents would get a new config."""

    def __init__(self):
        self.bumped: list[set[int]] = []

    @contextmanager
    def bumping_revisions_for_nodes(self, node_ids):
        yield
        if node_ids:
            self.bumped.append(set(node_ids))


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = DatabaseManager(Connection(backend="sqlite", dbname="inventory.db"))
    db.create_tables()
    inventory = SimpleNamespace(db=db, placements=Placements(db), telemetry_agent_manager=RecordingTelemetry())
    inventory.sites = SiteService(SiteAdapter(DatabasePlugin(db, Site)), inventory=inventory)
    inventory.regions = RegionService(RegionAdapter(DatabasePlugin(db, Region)), db, inventory=inventory)
    inventory.zones = AvailabilityZoneService(
        AvailabilityZoneAdapter(DatabasePlugin(db, AvailabilityZone)), db, inventory=inventory
    )
    return inventory


def add_region(inventory, name):
    return run(inventory.regions.create(RegionCreate(name=name)))


def add_zone(inventory, name, region):
    return run(inventory.zones.create(AvailabilityZoneCreate(name=name, region=region)))


def add_site(inventory, name, **fields):
    return run(inventory.sites.create(SiteCreate(name=name, **fields)))


def sites_of(inventory, region):
    return [(s.name, s.availability_zone) for s in run(inventory.regions.get(region.id)).sites]


def refused(call) -> HTTPException:
    with pytest.raises(HTTPException) as caught:
        run(call)
    return caught.value


# ── placing a site ─────────────────────────────────────────────────────────────────────────────────────────────


def test_a_site_is_placed_in_a_region_or_a_zone_and_its_region_follows(inventory):
    add_region(inventory, "north")
    add_zone(inventory, "sto-dc", "north")

    direct = add_site(inventory, "upp", region="north")
    zoned = add_site(inventory, "sto", availability_zone="sto-dc")
    nowhere = add_site(inventory, "lab")

    assert (direct.region, direct.availability_zone) == ("north", None)
    assert (zoned.region, zoned.availability_zone) == ("north", "sto-dc")
    assert (nowhere.region, nowhere.availability_zone) == (None, None)


def test_a_site_is_never_placed_in_both_a_region_and_a_zone():
    with pytest.raises(ValidationError):
        SiteCreate(name="sto", region="north", availability_zone="sto-dc")
    with pytest.raises(ValidationError):
        SiteUpdate(region="north", availability_zone="sto-dc")


def test_a_region_or_zone_that_does_not_exist_is_refused(inventory):
    add_region(inventory, "north-east")

    assert refused(inventory.sites.create(SiteCreate(name="sto", region="north"))).status_code == 422
    assert refused(inventory.sites.create(SiteCreate(name="sto", availability_zone="dc"))).status_code == 422
    assert run(inventory.sites.query()).items == []


def test_placing_a_site_replaces_its_placement(inventory):
    add_region(inventory, "north")
    add_region(inventory, "south")
    add_zone(inventory, "sto-dc", "north")
    site = add_site(inventory, "sto", availability_zone="sto-dc")

    moved = run(inventory.sites.update(site.id, SiteUpdate(region="south")))
    assert (moved.region, moved.availability_zone) == ("south", None)

    rezoned = run(inventory.sites.update(site.id, SiteUpdate(availability_zone="sto-dc")))
    assert (rezoned.region, rezoned.availability_zone) == ("north", "sto-dc")

    cleared = run(inventory.sites.update(site.id, SiteUpdate(availability_zone=None)))
    assert (cleared.region, cleared.availability_zone) == (None, None)


def test_an_update_without_a_placement_leaves_it_alone(inventory):
    add_region(inventory, "north")
    site = add_site(inventory, "sto", region="north")

    updated = run(inventory.sites.update(site.id, SiteUpdate(city="Stockholm")))

    assert (updated.city, updated.region) == ("Stockholm", "north")


def test_moving_a_site_gives_the_agents_of_its_nodes_a_new_config(inventory):
    add_region(inventory, "north")
    site = add_site(inventory, "sto")
    with Session(inventory.db.connection.engine) as session:
        logical_node = LogicalNode(hostname="sto-sw1", role="access", site="sto")
        session.add(logical_node)
        session.flush()
        node = Node(asset_ref_id=1, logical_node_id=logical_node.id)
        session.add(node)
        session.commit()
        node_id = node.id

    run(inventory.sites.update(site.id, SiteUpdate(city="Stockholm")))
    run(inventory.sites.update(site.id, SiteUpdate(region="north")))

    assert inventory.telemetry_agent_manager.bumped == [{node_id}]


# ── regions and zones ──────────────────────────────────────────────────────────────────────────────────────────


def test_a_region_lists_its_zones_and_every_site_in_it(inventory):
    north = add_region(inventory, "north")
    add_region(inventory, "north-east")
    add_zone(inventory, "sto-dc", "north")
    add_site(inventory, "upp", region="north")
    add_site(inventory, "sto", availability_zone="sto-dc")
    add_site(inventory, "hel", region="north-east")

    region = run(inventory.regions.get(north.id))

    assert [(z.id, z.name) for z in region.availability_zones] == [(1, "sto-dc")]
    assert sites_of(inventory, north) == [("sto", "sto-dc"), ("upp", None)]


def test_a_zone_lists_its_region_and_sites(inventory):
    add_region(inventory, "north")
    zone = add_zone(inventory, "sto-dc", "north")
    add_site(inventory, "sto", availability_zone="sto-dc")

    found = run(inventory.zones.get(zone.id))

    assert (found.region, [s.name for s in found.sites]) == ("north", ["sto"])


def test_zones_are_listed_by_their_region(inventory):
    add_region(inventory, "north")
    add_region(inventory, "north-east")
    add_zone(inventory, "sto-dc", "north")
    add_zone(inventory, "hel-dc", "north-east")

    names = lambda **filters: [z.name for z in run(inventory.zones.query(**filters)).items]  # noqa: E731

    assert names(region=["north"]) == ["sto-dc"]
    assert names(region=["NORTH-EAST"]) == ["hel-dc"]
    assert sorted(names()) == ["hel-dc", "sto-dc"]


def test_moving_a_zone_moves_its_sites(inventory):
    add_region(inventory, "north")
    add_region(inventory, "south")
    zone = add_zone(inventory, "dc", "north")
    site = add_site(inventory, "sto", availability_zone="dc")

    moved = run(inventory.zones.update(zone.id, AvailabilityZoneUpdate(region="south")))

    assert moved.region == "south"
    assert run(inventory.sites.get(site.id)).region == "south"


def test_a_region_or_zone_that_is_in_use_cannot_be_deleted(inventory):
    north = add_region(inventory, "north")
    zone = add_zone(inventory, "sto-dc", "north")
    add_site(inventory, "sto", availability_zone="sto-dc")

    assert refused(inventory.zones.delete(zone.id)).status_code == 409
    assert refused(inventory.regions.delete(north.id)).status_code == 409


def test_an_empty_region_or_zone_can_be_deleted(inventory):
    north = add_region(inventory, "north")
    zone = add_zone(inventory, "sto-dc", "north")

    assert run(inventory.zones.delete(zone.id)) is True
    assert run(inventory.regions.delete(north.id)) is True


@pytest.mark.parametrize("kind", ["region", "zone", "site"])
def test_names_are_unique(inventory, kind):
    add_region(inventory, "north")
    add = {
        "region": lambda: inventory.regions.create(RegionCreate(name="north")),
        "zone": lambda: inventory.zones.create(AvailabilityZoneCreate(name="dc", region="north")),
        "site": lambda: inventory.sites.create(SiteCreate(name="sto")),
    }[kind]
    if kind != "region":
        run(add())

    assert refused(add()).status_code == 409


def test_a_region_can_be_renamed_and_keeps_its_sites(inventory):
    north = add_region(inventory, "north")
    site = add_site(inventory, "sto", region="north")

    run(inventory.regions.update(north.id, RegionUpdate(name="nordics")))

    assert run(inventory.sites.get(site.id)).region == "nordics"


# ── the `region` and `availability_zone` filters of the lists ─────────────────────────────────────────────────


def place(inventory, placements):
    """`placements` maps a region to the sites placed directly in it; a site is made once."""
    for region, sites in placements.items():
        add_region(inventory, region)
        for site in sites:
            add_site(inventory, site, region=region)


def names_in(inventory, region):
    return inventory.placements.site_names_in(region)


def test_a_whole_region_name_means_that_region_only(inventory):
    place(inventory, {"eu": ["a"], "eu-north": ["b"]})

    assert names_in(inventory, "eu") == ["a"]
    assert names_in(inventory, "eu-north") == ["b"]


def test_a_part_of_a_name_still_means_every_region_that_has_it(inventory):
    place(inventory, {"eu-north": ["a"], "eu-south": ["b"]})
    add_site(inventory, "c")

    assert names_in(inventory, "eu") == ["a", "b"]
    assert names_in(inventory, "north") == ["a"]


def test_a_whole_name_wins_when_the_region_has_no_sites(inventory):
    place(inventory, {"eu": [], "eu-north": ["b"]})

    assert names_in(inventory, "eu") == []
    assert names_in(inventory, "eu-n") == ["b"]


def test_the_whole_name_is_compared_ignoring_case(inventory):
    place(inventory, {"eu": ["a"], "eu-north": ["b"]})

    assert names_in(inventory, "EU") == ["a"]
    assert names_in(inventory, "Eu-North") == ["b"]


def test_a_region_is_its_sites_directly_and_through_its_zones(inventory):
    place(inventory, {"eu": ["a"]})
    add_zone(inventory, "eu-dc", "eu")
    add_site(inventory, "b", availability_zone="eu-dc")

    assert names_in(inventory, "eu") == ["a", "b"]
    assert inventory.placements.site_names_in_zone("eu-dc") == ["b"]


def test_a_name_no_region_has_means_no_sites(inventory):
    place(inventory, {"eu": ["a"]})

    assert names_in(inventory, "asia") == []


def test_the_site_list_takes_a_region_and_a_zone(inventory):
    place(inventory, {"eu": ["a"], "eu-north": ["b"]})
    add_zone(inventory, "eu-dc", "eu")
    add_site(inventory, "c", availability_zone="eu-dc")

    names = lambda **f: sorted(s.name for s in run(inventory.sites.query(**f)).items)  # noqa: E731

    assert names(region=["eu"]) == ["a", "c"]
    assert names(region=["north"]) == ["b"]
    assert names(availability_zone=["eu-dc"]) == ["c"]
    assert names(region=["eu-north"], availability_zone=["eu-dc"]) == []


def test_the_logical_node_list_takes_a_region_and_a_zone(inventory):
    place(inventory, {"eu": ["a"], "eu-north": ["b"]})
    add_zone(inventory, "eu-dc", "eu")
    add_site(inventory, "c", availability_zone="eu-dc")
    with Session(inventory.db.connection.engine) as session:
        session.add_all([LogicalNode(hostname=f"sw-{site}", role="core", site=site) for site in "abc"])
        session.commit()
    service = LogicalNodeService(
        LogicalNodeAdapter(DatabasePlugin(inventory.db, LogicalNode)),
        config_compiler=None,
        integrations=None,
        db_manager=inventory.db,
    )

    listed = lambda **f: {n.hostname: (n.region, n.availability_zone) for n in run(service.query(**f)).items}  # noqa: E731

    assert listed(region=["eu"]) == {"sw-a": ("eu", None), "sw-c": ("eu", "eu-dc")}
    assert listed(region=["north"]) == {"sw-b": ("eu-north", None)}
    assert listed(availability_zone=["eu-dc"]) == {"sw-c": ("eu", "eu-dc")}


def test_the_node_list_takes_a_region_and_a_zone(inventory):
    place(inventory, {"eu": ["a"], "eu-north": ["b"]})
    add_zone(inventory, "eu-dc", "eu")
    add_site(inventory, "c", availability_zone="eu-dc")
    with Session(inventory.db.connection.engine) as session:
        for site in "abc":
            logical_node = LogicalNode(hostname=f"sw-{site}", role="core", site=site, sequence=1)
            asset = Asset(
                vendor="cisco", hardware_model="C9300", serial_number=f"SN-{site}", os="cisco_iosxe", os_version="17.9"
            )
            session.add_all([logical_node, asset])
            session.flush()
            session.add(Node(asset_ref_id=asset.id, logical_node_id=logical_node.id))
        session.commit()

    def get_asset(asset_id):
        with Session(inventory.db.connection.engine) as session:
            return session.get(Asset, asset_id)

    inventory.assets = SimpleNamespace(adapter=SimpleNamespace(get=get_asset))
    service = NodeService(NodeAdapter(DatabasePlugin(inventory.db, Node)), inventory)

    listed = lambda **f: {n.hostname: (n.region, n.availability_zone) for n in run(service.query(**f)).items}  # noqa: E731

    assert listed(region=["eu"]) == {"sw-a": ("eu", None), "sw-c": ("eu", "eu-dc")}
    assert listed(region=["north"]) == {"sw-b": ("eu-north", None)}
    assert listed(availability_zone=["eu-dc"], site=["c"]) == {"sw-c": ("eu", "eu-dc")}
