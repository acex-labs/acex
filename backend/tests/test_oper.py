"""Operational state: the latest snapshot per node and kind, sent by collectors and read by node and place."""

import asyncio
from types import SimpleNamespace

import pytest
from acex.api import auth as _auth
from acex.api.routers.oper import create_router
from acex.interface_naming import NodeInterfaceNaming
from acex.lldp.lldp_neighbor_manager import LldpNeighborManager
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.models.regions import AvailabilityZone, Region
from acex.models.sites import Site
from acex.oper.state import OperState
from acex_devkit.drivers import InterfaceIdentity
from acex_devkit.models.lldp_neighbor import LldpNeighborEntry
from acex_devkit.models.oper import FactsUpload, LldpNeighborsUpload, OperKind
from acex_devkit.models.platform import OS, Vendor
from acex_devkit.models.state import DeviceFacts
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

FACTS = DeviceFacts(vendor=Vendor.cisco, os=OS.cisco_iosxe, os_version="17.9.4", serial_number="FOC1")


class Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            north = Region(name="north")
            session.add(north)
            session.flush()
            zone = AvailabilityZone(name="north-a", region_id=north.id)
            session.add(zone)
            session.flush()
            session.add(Site(name="HQ", availability_zone_id=zone.id))
            session.add(Site(name="Branch"))
            session.commit()

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def add_node(self, hostname: str, site: str) -> int:
        with Session(self.engine) as session:
            ln = LogicalNode(hostname=hostname, site=site)
            session.add(ln)
            session.flush()
            node = Node(asset_ref_id=ln.id, logical_node_id=ln.id)
            session.add(node)
            session.commit()
            return node.id


class Ports:
    """The naming of every node: `Gi0/N` at index N - 1."""

    def identity(self, name):
        return InterfaceIdentity(type="ethernetCsmacd", index=int(name[4:]) - 1) if name.startswith("Gi0/") else None


@pytest.fixture
def world(monkeypatch):
    db = Db()
    monkeypatch.setattr(NodeInterfaceNaming, "_read", _ports)
    state = OperState(db, node_instances=None, lldp_neighbors=LldpNeighborManager(db))
    return SimpleNamespace(db=db, state=state, hq=db.add_node("hq-sw1", "HQ"), branch=db.add_node("br-sw1", "Branch"))


async def _ports(self, node_id):
    return Ports()


def hostnames(world, **filters) -> list[str]:
    return [snapshot.node for snapshot in asyncio.run(world.state.list(OperKind.facts, **filters))]


def test_the_kinds_are_listed():
    state = OperState(Db(), None, None)

    assert [k.kind for k in state.kinds()] == [OperKind.facts, OperKind.lldp_neighbors]


def test_a_snapshot_replaces_the_one_before_and_says_whether_it_changed(world):
    first = world.state.upload(FactsUpload(node_id=world.hq, data=FACTS))
    again = world.state.upload(FactsUpload(node_id=world.hq, data=FACTS))
    newer = world.state.upload(FactsUpload(node_id=world.hq, data=FACTS.model_copy(update={"os_version": "17.12.1"})))

    assert (first.changed, again.changed, newer.changed) == (True, False, True)
    snapshot = asyncio.run(world.state.get(OperKind.facts, world.hq))
    assert (snapshot.node, snapshot.data.os_version) == ("hq-sw1", "17.12.1")
    assert snapshot.collected_at.replace(tzinfo=None) == newer.collected_at.replace(tzinfo=None)


def test_snapshots_are_listed_by_node_and_by_place(world):
    for node_id in (world.hq, world.branch):
        world.state.upload(FactsUpload(node_id=node_id, data=FACTS))

    assert hostnames(world) == ["hq-sw1", "br-sw1"]
    assert hostnames(world, site="Branch") == ["br-sw1"]
    assert hostnames(world, region="north") == hostnames(world, availability_zone="north-a") == ["hq-sw1"]
    assert hostnames(world, node_ids=[world.branch], region="north") == []
    assert hostnames(world, scope={world.branch}) == ["br-sw1"]


def test_a_node_without_a_snapshot_or_an_unknown_node_is_not_found(world):
    with pytest.raises(HTTPException) as missing:
        asyncio.run(world.state.get(OperKind.facts, world.hq))
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException):
        world.state.upload(FactsUpload(node_id=999, data=FACTS))


def test_lldp_neighbours_have_the_local_port_by_name_and_identity(world):
    neighbours = [
        LldpNeighborEntry(local_interface="Gi0/2", remote_device="br-sw1", remote_interface="Gi0/1"),
        LldpNeighborEntry(local_interface="mgmt0", remote_device="oob-sw", remote_interface="Gi1"),
    ]

    sent = world.state.upload(LldpNeighborsUpload(node_id=world.hq, data=neighbours))
    unchanged = world.state.upload(LldpNeighborsUpload(node_id=world.hq, data=neighbours))
    [snapshot] = asyncio.run(world.state.list(OperKind.lldp_neighbors))

    assert (sent.changed, unchanged.changed) == (True, False)
    port, mgmt = snapshot.data
    assert port.local_interface_identity == InterfaceIdentity(type="ethernetCsmacd", index=1)
    assert port.remote_node_id == world.branch
    assert mgmt.local_interface_identity is None and mgmt.remote_node_id is None


def test_the_routes_read_and_write_with_their_permissions(world, monkeypatch):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(oper=world.state)))
    roles = ["oper.read"]
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "x", "roles": roles}
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")
    monkeypatch.setattr(_auth, "_ROLES_CLAIMS", ("roles",))
    upload = {"kind": "facts", "node_id": world.hq, "data": FACTS.model_dump(mode="json")}

    with TestClient(app) as client:
        assert client.post("/api/v1/oper/snapshots", json=upload).status_code == 403
        roles.append("oper.report")
        assert client.post("/api/v1/oper/snapshots", json=upload).json()["changed"] is True
        assert [k["kind"] for k in client.get("/api/v1/oper").json()] == ["facts", "lldp_neighbors"]
        listed = client.get("/api/v1/oper/facts", params={"node_id": [world.hq, world.branch]}).json()
        assert [(s["kind"], s["node"]) for s in listed] == [("facts", "hq-sw1")]
        assert client.get(f"/api/v1/oper/facts/{world.hq}").json()["data"]["serial_number"] == "FOC1"
        assert client.get(f"/api/v1/oper/lldp_neighbors/{world.hq}").status_code == 404
        assert client.get("/api/v1/oper/routes").status_code == 422
