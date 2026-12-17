"""How much of the inventory there is and how its nodes divide: of everything, or of the sites of a region, a zone or
a site, as the lists filter them."""

import pytest
from acex.database import Connection, DatabaseManager
from acex.inventory.summary import InventorySummaryService
from acex.models import Asset, AssetCluster, LogicalNode, Node, Region, Site
from acex.models.asset import AssetClusterLink
from acex.models.regions import AvailabilityZone
from acex.placements import Placements
from acex_devkit.models.node_response import AssetRefType, NodeAdminStatus


class Inventory:
    """Two regions with sites, one with a zone; a third region with none; a site placed nowhere."""

    def __init__(self, db):
        self.db = db
        with next(db.get_session()) as session:
            eu, us, _ = (self.add(session, Region(name=n)) for n in ("EU", "US", "APAC"))
            zone = self.add(session, AvailabilityZone(name="eu-1", region_id=eu.id))
            self.add(session, Site(name="sto", availability_zone_id=zone.id))
            self.add(session, Site(name="ams", region_id=eu.id))
            self.add(session, Site(name="nyc", region_id=us.id))
            self.add(session, Site(name="lab"))
            self.node(session, "sto-core", "sto", "core", self.asset(session, "cisco", "cisco_iosxe", "1"))
            self.node(
                session,
                "sto-acc",
                "sto",
                "access",
                self.asset(session, "juniper", "juniper_junos", "2"),
                admin_status=NodeAdminStatus.decommissioned,
            )
            # A cluster of two, counted by its first asset.
            first = self.asset(session, "cisco", "cisco_nxos", "3")
            second = self.asset(session, "cisco", "cisco_iosxe", "4")
            cluster = self.add(session, AssetCluster(name="ams-pair"))
            session.add(AssetClusterLink(cluster_id=cluster.id, asset_id=first.id))
            session.add(AssetClusterLink(cluster_id=cluster.id, asset_id=second.id))
            self.node(session, "ams-leaf", "ams", "leaf", cluster, ref=AssetRefType.asset_cluster)
            self.node(session, "nyc-core", "nyc", "core", self.asset(session, "cisco", "cisco_iosxe", "5"))
            self.asset(session, "cisco", "cisco_iosxe", "spare")
            session.commit()

    @staticmethod
    def add(session, row):
        session.add(row)
        session.flush()
        return row

    def asset(self, session, vendor, os, serial):
        return self.add(session, Asset(vendor=vendor, os=os, serial_number=serial, hardware_model="m"))

    def node(self, session, hostname, site, role, runs_on, ref=AssetRefType.asset, **fields):
        logical = self.add(session, LogicalNode(hostname=hostname, site=site, role=role))
        self.add(session, Node(asset_ref_id=runs_on.id, asset_ref_type=ref, logical_node_id=logical.id, **fields))


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = DatabaseManager(Connection(backend="sqlite", dbname="summary.db"))
    db.create_tables()
    Inventory(db)
    return InventorySummaryService(db, Placements(db))


def shares(found):
    return {s.value: s.count for s in found}


def test_everything_is_counted_and_divided(service):
    summary = service.summary()

    assert (summary.regions, summary.availability_zones, summary.sites, summary.nodes, summary.assets) == (
        3,
        1,
        4,
        4,
        6,
    )
    assert shares(summary.nodes_by_role) == {"core": 2, "access": 1, "leaf": 1}
    assert summary.nodes_by_role[0].value == "core"
    assert shares(summary.nodes_by_admin_status) == {"planned": 3, "decommissioned": 1}
    assert shares(summary.nodes_by_vendor) == {"cisco": 3, "juniper": 1}


def test_a_node_on_a_cluster_is_counted_by_the_clusters_first_asset(service):
    assert shares(service.summary().nodes_by_os) == {"cisco_iosxe": 2, "juniper_junos": 1, "cisco_nxos": 1}


def test_each_region_and_zone_has_its_sites_and_nodes_and_an_empty_region_is_there(service):
    summary = service.summary()

    assert {r.name: (r.sites, r.nodes) for r in summary.per_region} == {"APAC": (0, 0), "EU": (2, 3), "US": (1, 1)}
    assert {z.name: (z.sites, z.nodes) for z in summary.per_availability_zone} == {"eu-1": (1, 2)}
    assert {s.name: (s.region, s.availability_zone, s.nodes) for s in summary.per_site} == {
        "ams": ("EU", None, 1),
        "lab": (None, None, 0),
        "nyc": ("US", None, 1),
        "sto": ("EU", "eu-1", 2),
    }


def test_a_region_is_its_sites_directly_and_through_its_zones(service):
    summary = service.summary(region=["eu"])

    assert (summary.regions, summary.availability_zones, summary.sites, summary.nodes) == (1, 1, 2, 3)
    assert summary.assets == 4  # the two at sto and both of the cluster at ams; not the spare
    assert shares(summary.nodes_by_role) == {"core": 1, "access": 1, "leaf": 1}


def test_a_zone_and_a_site_narrow_it(service):
    assert service.summary(availability_zone=["eu-1"]).nodes == 2
    by_site = service.summary(site=["nyc"])
    assert (by_site.regions, by_site.sites, by_site.nodes, by_site.assets) == (1, 1, 1, 1)


def test_a_place_that_is_not_one_has_nothing(service):
    summary = service.summary(region=["nowhere"])

    assert (summary.regions, summary.sites, summary.nodes, summary.assets) == (0, 0, 0, 0)
    assert summary.nodes_by_role == [] and summary.per_site == []
