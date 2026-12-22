"""The OS version a node reports is kept on its asset, so that software compliance follows the device."""

import logging
from contextlib import contextmanager

import pytest
from acex.compliance.software import ApprovedVersions, SoftwareCheck
from acex.database import Connection, DatabaseManager
from acex.lldp.lldp_neighbor_manager import LldpNeighborManager
from acex.models import Asset, AssetCluster, AssetClusterLink, Node
from acex.models.authorship import ACTOR
from acex.models.logical_node import LogicalNode
from acex.oper.state import OperState
from acex_devkit.models.compliance import SoftwareStatus
from acex_devkit.models.node_response import AssetRefType
from acex_devkit.models.oper import FactsUpload, OperKind
from acex_devkit.models.platform import OS, Vendor
from acex_devkit.models.policy import SoftwarePolicyResponse
from acex_devkit.models.state import DeviceFacts
from sqlmodel import Session

GOLDEN = ApprovedVersions(
    [
        SoftwarePolicyResponse(
            id=1, vendor="cisco", hardware_model="C9300-24T", os="cisco_iosxe", os_version="17.9.4a", golden=True
        )
    ]
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    manager = DatabaseManager(Connection(backend="sqlite", dbname="asset_version.db"))
    manager.create_tables()
    return manager


@pytest.fixture
def state(db):
    return OperState(db, node_instances=None, lldp_neighbors=LldpNeighborManager(db))


@contextmanager
def acting_as(name):
    """The request of a user or an agent, for what runs inside: the rows it changes name it as their last editor."""
    token = ACTOR.set(name)
    try:
        yield
    finally:
        ACTOR.reset(token)


def add_asset(db, serial="SN-1", version="17.3.1", os="cisco_iosxe", model="C9300-24T") -> int:
    with Session(db.connection.engine) as session:
        asset = Asset(vendor="cisco", serial_number=serial, hardware_model=model, os=os, os_version=version)
        session.add(asset)
        session.commit()
        return asset.id


def add_node(db, ref_id, hostname="sw1", ref_type=AssetRefType.asset) -> int:
    with Session(db.connection.engine) as session:
        logical_node = LogicalNode(hostname=hostname, role="access", site=None, sequence=1)
        session.add(logical_node)
        session.flush()
        node = Node(asset_ref_id=ref_id, asset_ref_type=ref_type, logical_node_id=logical_node.id)
        session.add(node)
        session.commit()
        return node.id


def facts(version, **given) -> DeviceFacts:
    return DeviceFacts(**{"vendor": Vendor.cisco, "os": OS.cisco_iosxe, "os_version": version, **given})


def upload(state, node_id, version, **given):
    return state.upload(FactsUpload(node_id=node_id, data=facts(version, **given)))


def asset_of(db, asset_id) -> Asset:
    with Session(db.connection.engine) as session:
        asset = session.get(Asset, asset_id)
        session.expunge(asset)
        return asset


def test_an_upgraded_switch_is_compliant_after_its_facts_arrive(db, state):
    asset_id = add_asset(db, version="17.3.1")
    node = add_node(db, asset_id)
    assert SoftwareCheck.status(asset_of(db, asset_id), GOLDEN) == (SoftwareStatus.not_allowed, "17.9.4a")

    upload(state, node, "17.9.4a")

    assert asset_of(db, asset_id).os_version == "17.9.4a"
    assert SoftwareCheck.status(asset_of(db, asset_id), GOLDEN) == (SoftwareStatus.golden, "17.9.4a")


def test_an_asset_that_has_no_version_gets_the_one_reported(db, state):
    asset_id = add_asset(db, version=None)
    node = add_node(db, asset_id)
    assert SoftwareCheck.status(asset_of(db, asset_id), GOLDEN)[0] == SoftwareStatus.unknown_version

    upload(state, node, "17.9.4a")

    assert SoftwareCheck.status(asset_of(db, asset_id), GOLDEN)[0] == SoftwareStatus.golden


def test_the_change_is_credited_to_whoever_sent_the_facts(db, state):
    asset_id = add_asset(db, version="17.3.1")
    node = add_node(db, asset_id)
    before = asset_of(db, asset_id)

    with acting_as("acex-agents"):
        upload(state, node, "17.9.4a")

    after = asset_of(db, asset_id)
    assert (before.updated_by, after.updated_by) == ("system", "acex-agents")
    assert after.updated_at > before.updated_at


@pytest.mark.parametrize("reported", ["17.9.4a", "17.09.04a", " 17.9.4a "])
def test_the_version_the_asset_has_is_left_alone_in_any_spelling(db, state, reported):
    asset_id = add_asset(db, version="17.9.4a")
    node = add_node(db, asset_id)
    before = asset_of(db, asset_id)

    with acting_as("acex-agents"):
        upload(state, node, reported)

    after = asset_of(db, asset_id)
    assert (after.os_version, after.updated_by, after.updated_at) == ("17.9.4a", "system", before.updated_at)


def test_only_the_version_is_taken_from_the_facts(db, state):
    asset_id = add_asset(db, version="17.12.1", model="C9300-24T")
    node = add_node(db, asset_id)

    # What the IOL image says of itself: another OS, no model and a serial number that is not its own.
    upload(state, node, "17.15.1", os=OS.cisco_ios, hardware_model=None, serial_number="1")

    after = asset_of(db, asset_id)
    assert (after.os_version, after.os, after.hardware_model, after.serial_number) == (
        "17.15.1",
        OS.cisco_iosxe,
        "C9300-24T",
        "SN-1",
    )


def test_a_version_the_os_does_not_accept_is_left_out_and_the_upload_still_succeeds(db, state, caplog):
    asset_id = add_asset(db, version="17.3.1")
    node = add_node(db, asset_id)

    with caplog.at_level(logging.WARNING):
        result = upload(state, node, "Version 17.9")

    assert result.kind is OperKind.facts
    assert asset_of(db, asset_id).os_version == "17.3.1"
    assert "Version 17.9" in caplog.text


@pytest.mark.parametrize("reported", [None, "", "   "])
def test_facts_without_a_version_change_nothing(db, state, reported):
    asset_id = add_asset(db, version="17.3.1")
    node = add_node(db, asset_id)

    upload(state, node, reported)

    assert asset_of(db, asset_id).os_version == "17.3.1"


def test_the_members_of_a_cluster_are_left_as_they_are(db, state):
    members = [add_asset(db, serial="SN-A", version="17.3.1"), add_asset(db, serial="SN-B", version="17.3.1")]
    with Session(db.connection.engine) as session:
        cluster = AssetCluster(name="stack1")
        session.add(cluster)
        session.flush()
        for order, member in enumerate(members):
            session.add(AssetClusterLink(asset_id=member, cluster_id=cluster.id, order=order))
        session.commit()
        cluster_id = cluster.id
    node = add_node(db, cluster_id, ref_type=AssetRefType.asset_cluster)

    upload(state, node, "17.9.4a")

    assert [asset_of(db, m).os_version for m in members] == ["17.3.1", "17.3.1"]


def test_a_node_whose_asset_is_gone_still_stores_its_facts(db, state):
    node = add_node(db, 9999)

    result = upload(state, node, "17.9.4a")

    assert result.changed is True


def test_a_failure_to_keep_the_asset_does_not_fail_the_upload(db, state, monkeypatch, caplog):
    asset_id = add_asset(db, version="17.3.1")
    node = add_node(db, asset_id)

    def broken(node_id, data):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(state.asset_versions, "apply", broken)

    with caplog.at_level(logging.ERROR):
        result = upload(state, node, "17.9.4a")

    assert result.changed is True
    assert "the database went away" in caplog.text
