"""CVEs: ingestion, applicability to the inventory, the targets discovery fetches, and handling by people."""

import itertools
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from acex.api import auth as _auth
from acex.api.routers.cves import create_router
from acex.audit import AuditLog
from acex.credentials.credential_manager import CredentialManager
from acex.cve.applicability import Applicability, CveMatches, InventoryAsset, PlatformMatcher
from acex.cve.cve_manager import CveManager
from acex.models import Asset, AssetCluster, AssetClusterLink, Node
from acex.models.credential import CredentialField
from acex.models.cve import Cve, CveCpeMatch, CveMatch, CvePlatform, CveState
from acex.models.logical_node import LogicalNode
from acex_devkit.models.cpe import CpeConfiguration
from acex_devkit.models.credential import CredentialCreate
from acex_devkit.models.cve import CveCreate, CveStateUpdate, CveTargetCreate
from acex_devkit.models.job import JobResponse
from acex_devkit.models.node_response import AssetRefType
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

SERIALS = itertools.count(1)


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session

    def add_asset(self, vendor, os, version, model="C9300-24T", hostname=None):
        """An asset, and a node of its own when it has a hostname."""
        with Session(self.engine) as session:
            serial = f"SN{next(SERIALS)}"
            asset = Asset(vendor=vendor, serial_number=serial, hardware_model=model, os=os, os_version=version)
            session.add(asset)
            session.flush()
            if hostname:
                self.add_node(session, asset.id, hostname, AssetRefType.asset)
            session.commit()
            return asset.id

    def add_cluster(self, hostname, *asset_ids):
        with Session(self.engine) as session:
            cluster = AssetCluster(name=hostname)
            session.add(cluster)
            session.flush()
            session.add_all(AssetClusterLink(asset_id=a, cluster_id=cluster.id) for a in asset_ids)
            self.add_node(session, cluster.id, hostname, AssetRefType.asset_cluster)
            session.commit()

    @staticmethod
    def add_node(session, ref_id, hostname, ref_type):
        logical_node = LogicalNode(hostname=hostname, role="access", site="sto", sequence=1)
        session.add(logical_node)
        session.flush()
        session.add(Node(asset_ref_id=ref_id, asset_ref_type=ref_type, logical_node_id=logical_node.id))

    def upgrade(self, asset_id, version):
        with Session(self.engine) as session:
            session.get(Asset, asset_id).os_version = version
            session.commit()


def criterion(criteria, vulnerable=True, **bounds):
    return {"criteria": criteria, "vulnerable": vulnerable, **bounds}


def nvd_configuration(*matches, operator="OR"):
    """One configuration in NVD's own spelling."""
    return {"nodes": [{"operator": operator, "negate": False, "cpeMatch": list(matches)}]}


IOSXE_1794A = criterion("cpe:2.3:o:cisco:ios_xe:17.9.4a:*:*:*:*:*:*:*")
IOSXE_BEFORE_17_12 = criterion(
    "cpe:2.3:o:cisco:ios_xe:*:*:*:*:*:*:*:*", versionStartIncluding="17.9.1", versionEndExcluding="17.12.1"
)


def cve(cve_id, *configurations, **fields) -> CveCreate:
    return CveCreate.model_validate({"cve_id": cve_id, "configurations": list(configurations), **fields})


def platform_asset(os, version, vendor="cisco", model="C9300-24T", asset_id=1):
    digest = Asset.platform_digest(vendor, os, version, model)
    return InventoryAsset(asset_id, vendor, os, version, model, digest, asset_id, f"sw{asset_id}", "sto")


def verdict(configurations, *assets):
    parsed = [CpeConfiguration.model_validate(c) for c in configurations]
    cpes = {}
    matchers = {a.platform_hash: PlatformMatcher(a.platform, cpes) for a in assets}
    applicability, affected = Applicability(list(assets)).evaluate(CveMatches.verdicts(parsed, matchers), bool(parsed))
    return str(applicability), affected


def rationale(assessment, valid_until=None):
    return CveStateUpdate(assessment=assessment, rationale=f"why {assessment}", valid_until=valid_until)


# --- matching ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "expected"),
    [("17.9.4a", ("affected", 1)), ("17.9.4", ("not_applicable", 0)), ("17.12.3a", ("not_applicable", 0))],
)
def test_an_exact_version_affects_only_that_version(version, expected):
    assert verdict([nvd_configuration(IOSXE_1794A)], platform_asset("cisco_iosxe", version)) == expected


@pytest.mark.parametrize(
    ("version", "expected"),
    [("17.9.1", "affected"), ("17.11.99", "affected"), ("17.12.1", "not_applicable"), ("17.6.5", "not_applicable")],
)
def test_a_version_range_is_read_with_the_os_version_scheme(version, expected):
    assert verdict([nvd_configuration(IOSXE_BEFORE_17_12)], platform_asset("cisco_iosxe", version))[0] == expected


def test_cisco_train_versions_are_unescaped_and_compared_ignoring_case():
    configuration = nvd_configuration(criterion("cpe:2.3:o:cisco:ios:15.2\\(7\\)e3:*:*:*:*:*:*:*"))
    assert verdict([configuration], platform_asset("cisco_ios", "15.2(7)E3"))[0] == "affected"
    assert verdict([configuration], platform_asset("cisco_ios", "15.2(7)E4"))[0] == "not_applicable"


def test_junos_release_written_in_the_update_field_and_any_update_of_a_release():
    service_release = nvd_configuration(criterion("cpe:2.3:o:juniper:junos:22.4:r1-s2:*:*:*:*:*:*"))
    every_update = nvd_configuration(criterion("cpe:2.3:o:juniper:junos:22.4:*:*:*:*:*:*:*"))
    asset = platform_asset("juniper_junos", "22.4R1-S2", vendor="juniper", model="MX204")
    assert verdict([service_release], asset)[0] == "affected"
    assert verdict([every_update], asset)[0] == "affected"
    other = platform_asset("juniper_junos", "22.4R2", vendor="juniper", model="MX204")
    assert verdict([service_release], other)[0] == "not_applicable"
    assert verdict([every_update], platform_asset("juniper_junos", "22.40R1", vendor="juniper"))[0] == "not_applicable"


@pytest.mark.parametrize(
    ("version", "expected"),
    [("22.4R1.10", "affected"), ("23.1R2-S1", "affected"), ("23.2R1", "not_applicable")],
)
def test_a_bound_given_as_a_release_train_covers_every_release_of_it(version, expected):
    up_to_23_1 = nvd_configuration(criterion("cpe:2.3:o:juniper:junos:*:*:*:*:*:*:*:*", versionEndIncluding="23.1"))
    asset = platform_asset("juniper_junos", version, vendor="juniper", model="PTX1000")
    assert verdict([up_to_23_1], asset)[0] == expected


def test_a_product_running_on_hardware_needs_the_asset_model():
    running_on = {
        "operator": "AND",
        "nodes": [
            {"operator": "OR", "cpeMatch": [criterion("cpe:2.3:o:juniper:junos:*:*:*:*:*:*:*:*")]},
            {
                "operator": "OR",
                "cpeMatch": [
                    criterion("cpe:2.3:h:juniper:mx204:-:*:*:*:*:*:*:*", vulnerable=False),
                    criterion("cpe:2.3:h:juniper:mx480:-:*:*:*:*:*:*:*", vulnerable=False),
                ],
            },
        ],
    }
    mx = platform_asset("juniper_junos", "22.4R1", vendor="juniper", model="MX-204")
    ex = platform_asset("juniper_junos", "22.4R1", vendor="juniper", model="EX4300-48T")
    assert verdict([running_on], mx)[0] == "affected"
    assert verdict([running_on], ex)[0] == "not_applicable"


def test_a_platform_criterion_alone_does_not_make_an_asset_affected():
    only_platform = nvd_configuration(
        criterion("cpe:2.3:o:cisco:ios_xe:*:*:*:*:*:*:*:*", vulnerable=False),
        criterion("cpe:2.3:a:cisco:webex:*:*:*:*:*:*:*:*"),
    )
    assert verdict([only_platform], platform_asset("cisco_iosxe", "17.9.4a"))[0] == "not_applicable"


def test_what_cannot_be_told_is_unknown_and_never_hides_an_affected_asset():
    undiscovered = platform_asset("cisco_iosxe", None, asset_id=2)
    assert verdict([nvd_configuration(IOSXE_1794A)], undiscovered) == ("unknown", 0)
    assert verdict([], platform_asset("cisco_iosxe", "17.9.4a")) == ("unknown", 0)
    affected = platform_asset("cisco_iosxe", "17.9.4a")
    assert verdict([nvd_configuration(IOSXE_1794A)], affected, undiscovered) == ("affected", 1)


def test_cisco_smb_firmware_is_named_by_the_hardware_model():
    configuration = nvd_configuration(
        criterion("cpe:2.3:o:cisco:cbs350-24p-4g_firmware:*:*:*:*:*:*:*:*", versionEndExcluding="3.3.0.16")
    )
    asset = platform_asset("cisco_smb", "3.2.0.84", model="CBS350-24P-4G")
    assert verdict([configuration], asset)[0] == "affected"
    other_model = platform_asset("cisco_smb", "3.2.0.84", model="CBS250-8T-D")
    assert verdict([configuration], other_model)[0] == "not_applicable"


# --- inventory --------------------------------------------------------------


def test_targets_are_the_os_products_the_nodes_run():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    db.add_asset("cisco", "cisco_iosxe", "17.12.3a", model="C9500-24Y4C", hostname="sw2")
    members = [db.add_asset("juniper", "juniper_junos", "22.4R1", model="EX4300-48T") for _ in range(2)]
    db.add_cluster("vc1", *members)
    db.add_asset("arista", "arista_eos", "4.30.3M")  # no node: nothing runs on it

    targets = CveManager(db).targets()

    assert [t.cpe for t in targets] == ["cpe:2.3:o:cisco:ios_xe", "cpe:2.3:o:juniper:junos"]
    assert targets[0].os_versions == ["17.12.3a", "17.9.4a"]
    assert targets[0].hardware_models == ["C9300-24T", "C9500-24Y4C"]
    assert (targets[0].assets, targets[1].assets) == (2, 2)


# --- ingestion and applicability --------------------------------------------


def test_a_scan_keeps_the_fields_and_lists_and_works_out_applicability():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    db.add_asset("cisco", "cisco_iosxe", "17.12.3a", hostname="sw2")
    manager = CveManager(db)
    configuration = nvd_configuration(IOSXE_1794A)

    created = manager.bulk_create(
        [
            cve(
                "CVE-2026-0001",
                configuration,
                cvss_score=9.8,
                base_severity="CRITICAL",
                cwes=["CWE-787", "CWE-787"],
                references=[{"url": "https://sec.cloudapps.cisco.com/x", "tags": ["Vendor Advisory", "Patch"]}],
                kev_added="2026-11-01",
            )
        ]
    )

    assert [(c.cve_id, str(c.applicability), c.affected_assets) for c in created] == [("CVE-2026-0001", "affected", 1)]
    full = manager.get(created[0].id)
    assert full.cwes == ["CWE-787"]
    assert full.references[0].tags == ["Vendor Advisory", "Patch"]
    assert full.kev_added == date(2026, 11, 1)
    assert full.configurations == [CpeConfiguration.model_validate(configuration)]
    assert [(a.hostname, str(a.applicability)) for a in full.assets] == [("sw1", "affected"), ("sw2", "not_applicable")]
    assert full.handling == "untriaged"
    with Session(db.engine) as session:
        match = session.exec(select(CveCpeMatch)).one()
        assert (match.vendor, match.product, match.version) == ("cisco", "ios_xe", "17.9.4a")


def test_a_rescan_replaces_the_lists_and_notes_what_nvd_changed():
    db = _Db()
    manager = CveManager(db)
    manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), cvss_score=7.5, cwes=["CWE-20"])])

    refreshed = manager.bulk_create([cve("CVE-2026-0001", cvss_score=9.8, cwes=["CWE-787"])])

    full = manager.get(refreshed[0].id)
    assert (full.cvss_score, full.cwes, full.configurations) == (9.8, ["CWE-787"], [])
    [nvd] = [e for e in manager.events(full.id) if e.kind == "nvd"]
    assert nvd.changes == {"cvss_score": ["7.5", "9.8"]}
    with Session(db.engine) as session:
        assert len(session.exec(select(Cve)).all()) == 1


def test_an_upgrade_changes_applicability_without_a_rescan_and_resolves_a_remediation():
    db = _Db()
    asset_id = db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_BEFORE_17_12))])
    manager.set_state(item.id, rationale("remediate"), "alice")
    assert manager.get(item.id).resolved is False

    db.upgrade(asset_id, "17.12.3a")
    full = manager.get(item.id)

    assert (str(full.applicability), full.affected_assets, full.resolved) == ("not_applicable", 0, True)
    assert full.expired is False
    assert manager.events(item.id)[0].changes["applicability"] == ["affected", "not_applicable"]
    assert manager.query(resolved=True).total == 1


def test_a_decision_is_reopened_when_more_assets_are_affected_than_when_it_was_made():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A))])
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    exception = CveStateUpdate(assessment="exception", rationale="lab", valid_until=tomorrow)
    manager.set_state(item.id, exception, "bob")

    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw2")
    full = manager.get(item.id)

    assert (full.handling, full.state.assessment, full.state.rationale) == ("untriaged", None, "lab")
    reopened = manager.events(item.id)[0]
    assert (reopened.source, reopened.actor, reopened.kind) == ("audit", "system", "cve.state.reopened")
    assert reopened.changes["assessment"] == ["exception", None]


def pass_valid_until(db, cve_id):
    with Session(db.engine) as session:
        session.get(CveState, cve_id).valid_until = datetime.now(UTC).date() - timedelta(days=1)
        session.commit()


def test_an_exception_that_expired_is_in_the_backlog():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A))])
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    manager.set_state(item.id, rationale("exception", tomorrow), "al")
    assert manager.query(backlog=True).total == 0

    pass_valid_until(db, item.id)
    full = manager.get(item.id)
    manager.get(item.id)  # noted once, however often it is read

    assert (full.handling, full.expired) == ("exception", True)
    passed = [e for e in manager.events(item.id) if e.kind == "expired"]
    assert len(passed) == 1 and passed[0].source == "observation"
    assert [i.cve_id for i in manager.query(backlog=True).items] == ["CVE-2026-0001"]


def test_a_decision_that_a_cve_does_not_apply_goes_back_to_triage_when_it_expires():
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001")])
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    manager.set_state(item.id, rationale("not_applicable", tomorrow), "alice")

    pass_valid_until(db, item.id)

    assert manager.get(item.id).handling == "untriaged"
    assert manager.events(item.id)[0].kind == "cve.state.reopened"


def test_the_backlog_holds_what_is_to_be_fixed_in_the_order_to_fix_it():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    asset = db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw2")
    manager = CveManager(db)
    affecting = nvd_configuration(IOSXE_1794A)
    items = manager.bulk_create(
        [
            cve("CVE-2026-0001", affecting, cvss_score=9.8),
            cve("CVE-2026-0002", affecting, cvss_score=5.0, kev_added="2026-11-01", kev_due="2026-11-22"),
            cve("CVE-2026-0003", affecting, cvss_score=4.0),
            cve("CVE-2026-0004", affecting, cvss_score=10.0),
            cve("CVE-2026-0005", affecting),
        ]
    )
    ids = {i.cve_id: i.id for i in items}
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    for cve_id in ("CVE-2026-0001", "CVE-2026-0002"):
        manager.set_state(ids[cve_id], rationale("remediate"), "alice")
    exception = rationale("exception", tomorrow)
    manager.set_state(ids["CVE-2026-0003"], exception, "bob")
    manager.set_state(ids["CVE-2026-0004"], exception, "bob")  # not expired: stays out
    pass_valid_until(db, ids["CVE-2026-0003"])

    backlog = manager.query(backlog=True, resolved=False, sort="backlog")

    assert [i.cve_id for i in backlog.items] == ["CVE-2026-0003", "CVE-2026-0002", "CVE-2026-0001"]
    assert backlog.items[0].expired is True

    # Fixed everywhere: resolved, out of the open backlog, still there with the resolved.
    for asset_id in (1, asset):
        db.upgrade(asset_id, "17.12.3a")
    assert manager.query(backlog=True, resolved=False).total == 0  # the expired exception too: nothing applies
    assert manager.query(backlog=True, resolved=True).total == 2


# --- hashes -----------------------------------------------------------------


def test_a_decision_is_flagged_when_nvd_changes_the_description_and_kept():
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", description="A flaw.")])
    manager.set_state(item.id, rationale("remediate"), "alice")

    manager.bulk_create([cve("CVE-2026-0001", description="A flaw.", references=[{"url": "https://x.example"}])])
    assert manager.get(item.id).handling == "remediate"  # a new link is not worth looking again

    manager.bulk_create([cve("CVE-2026-0001", description="A worse flaw.")])
    full = manager.get(item.id)

    assert (full.handling, full.state.assessment) == ("updated", "remediate")
    assert manager.query(handling=["updated"]).total == 1
    assert manager.query().handling_counts["updated"] == 1
    assert [e.message for e in manager.events(item.id) if e.kind == "nvd"] == ["NVD changed description"]

    manager.set_state(item.id, rationale("remediate"), "alice")  # looked at again
    assert manager.get(item.id).handling == "remediate"


def test_assets_of_one_platform_share_its_matches_and_an_upgrade_matches_only_the_new_platform():
    db = _Db()
    first = db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw2")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_BEFORE_17_12))])
    with Session(db.engine) as session:
        before = session.exec(select(CveMatch)).all()
        assert [m.verdict for m in before] == ["affected"]
        old_platform = before[0].platform_hash

    db.upgrade(first, "17.12.3a")
    full = manager.get(item.id)

    assert (str(full.applicability), full.affected_assets) == ("affected", 1)
    with Session(db.engine) as session:
        verdicts = {m.platform_hash: m.verdict for m in session.exec(select(CveMatch))}
        assert sorted(verdicts.values()) == ["affected", "not_applicable"]
        assert verdicts[old_platform] == "affected"
        assert len(session.exec(select(CvePlatform)).all()) == 2


def test_a_platform_no_asset_runs_any_more_is_forgotten():
    db = _Db()
    asset_id = db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_BEFORE_17_12))])

    db.upgrade(asset_id, "17.12.3a")
    manager.reconcile()

    with Session(db.engine) as session:
        assert [m.verdict for m in session.exec(select(CveMatch))] == ["not_applicable"]
        assert len(session.exec(select(CvePlatform)).all()) == 1


def test_a_cve_stored_without_a_hash_gets_one_and_its_decision_is_not_flagged():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), description="A flaw.")])
    manager.set_state(item.id, rationale("remediate"), "alice")
    with Session(db.engine) as session:
        content = session.get(Cve, item.id).content_hash
        session.get(Cve, item.id).content_hash = None
        session.get(Cve, item.id).matched_hash = None
        session.get(CveState, item.id).assessed_hash = None
        session.commit()

    full = manager.get(item.id)

    assert (full.handling, str(full.applicability)) == ("remediate", "affected")
    with Session(db.engine) as session:
        assert session.get(Cve, item.id).content_hash == content


# --- exposure ---------------------------------------------------------------


def node_of(db, hostname):
    with Session(db.engine) as session:
        logical = session.exec(select(LogicalNode).where(LogicalNode.hostname == hostname)).one()
        return session.exec(select(Node).where(Node.logical_node_id == logical.id)).one().id


def test_exposure_counts_per_node_what_affects_it_by_severity_and_what_is_to_be_triaged():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    db.add_asset("cisco", "cisco_iosxe", "17.12.3a", hostname="sw2")
    manager = CveManager(db)
    critical, high, medium = manager.bulk_create(
        [
            cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), base_severity="CRITICAL"),
            cve("CVE-2026-0002", nvd_configuration(IOSXE_BEFORE_17_12), base_severity="HIGH"),
            cve("CVE-2026-0003", nvd_configuration(IOSXE_1794A), base_severity="MEDIUM"),
        ]
    )
    manager.set_state(high.id, rationale("remediate"), "alice")

    assert manager.exposure() == {node_of(db, "sw1"): {"critical": 1, "high": 1, "untriaged": 2}}


def test_exposure_leaves_out_what_does_not_concern_us_and_what_is_resolved_but_counts_exceptions():
    db = _Db()
    asset_id = db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    excepted, not_concerned, remediated = manager.bulk_create(
        [
            cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), base_severity="CRITICAL"),
            cve("CVE-2026-0002", nvd_configuration(IOSXE_1794A), base_severity="CRITICAL"),
            cve("CVE-2026-0003", nvd_configuration(IOSXE_1794A), base_severity="HIGH"),
        ]
    )
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    manager.set_state(excepted.id, rationale("exception", tomorrow), "bob")
    manager.set_state(not_concerned.id, rationale("not_applicable"), "bob")
    manager.set_state(remediated.id, rationale("remediate"), "bob")
    sw1 = node_of(db, "sw1")
    assert manager.exposure() == {sw1: {"critical": 1, "high": 1, "untriaged": 0}}

    db.upgrade(asset_id, "17.12.3a")  # remediated: none of them applies any more

    assert manager.exposure() == {}


def test_exposure_counts_a_cve_changed_since_it_was_assessed_as_to_be_triaged():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), description="A flaw.")])
    manager.set_state(item.id, rationale("remediate"), "alice")
    assert manager.exposure()[node_of(db, "sw1")]["untriaged"] == 0

    manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), description="A worse flaw.")])

    assert manager.exposure()[node_of(db, "sw1")]["untriaged"] == 1


def test_exposure_counts_a_cve_once_for_a_cluster_whatever_members_it_affects():
    db = _Db()
    first = db.add_asset("cisco", "cisco_iosxe", "17.9.4a")
    second = db.add_asset("cisco", "cisco_iosxe", "17.9.5")
    db.add_cluster("core1", first, second)
    manager = CveManager(db)
    manager.bulk_create([cve("CVE-2026-0001", nvd_configuration(IOSXE_BEFORE_17_12), base_severity="CRITICAL")])

    assert manager.exposure() == {node_of(db, "core1"): {"critical": 1, "high": 0, "untriaged": 1}}


# --- API --------------------------------------------------------------------


def _api(manager, user="alice"):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(cves=manager)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"preferred_username": user}
    return TestClient(app)


def test_list_filters_sorts_and_counts():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    manager.bulk_create(
        [
            cve("CVE-2026-0001", nvd_configuration(IOSXE_1794A), cvss_score=5.0),
            cve("CVE-2026-0002", nvd_configuration(IOSXE_1794A), cvss_score=9.8, kev_added="2026-11-01"),
            cve("CVE-2026-0003", nvd_configuration(IOSXE_BEFORE_17_12.copy() | {"versionEndExcluding": "17.9.0"})),
            cve("CVE-2026-0004"),
        ]
    )

    with _api(manager) as client:
        page = client.get("/api/v1/cves").json()
        affected = client.get("/api/v1/cves", params={"applicability": "affected"}).json()
        kev = client.get("/api/v1/cves", params={"kev": True}).json()
        searched = client.get("/api/v1/cves", params={"q": "0003"}).json()
        bad_sort = client.get("/api/v1/cves", params={"sort": "nope"})

    assert [i["cve_id"] for i in page["items"]] == ["CVE-2026-0002", "CVE-2026-0001", "CVE-2026-0004", "CVE-2026-0003"]
    assert page["applicability_counts"] == {"affected": 2, "unknown": 1, "not_applicable": 1}
    assert page["handling_counts"] == {
        "untriaged": 4,
        "updated": 0,
        "remediate": 0,
        "not_applicable": 0,
        "exception": 0,
    }
    assert affected["total"] == 2
    assert affected["applicability_counts"]["unknown"] == 1
    assert [i["cve_id"] for i in kev["items"]] == ["CVE-2026-0002"]
    assert [i["cve_id"] for i in searched["items"]] == ["CVE-2026-0003"]
    assert bad_sort.status_code == 400


def test_state_is_set_by_a_person_and_noted_in_the_history():
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001")])

    with _api(manager) as client:
        url = f"/api/v1/cves/{item.id}"
        missing_date = client.put(f"{url}/state", json={"assessment": "exception", "rationale": "window"})
        missing_rationale = client.put(f"{url}/state", json={"assessment": "remediate"})
        saved = client.put(
            f"{url}/state", json={"assessment": "exception", "valid_until": "2099-01-01", "rationale": "window"}
        )
        events = client.get(f"{url}/events").json()
        unknown = client.put("/api/v1/cves/999/state", json={})

    assert (missing_date.status_code, missing_rationale.status_code) == (422, 422)
    assert saved.status_code == 200
    assert saved.json()["handling"] == "exception"
    state = saved.json()["state"]
    assert (state["assessment"], state["rationale"], state["updated_by"]) == ("exception", "window", "alice")
    assert (events[0]["actor"], events[0]["kind"], events[0]["source"]) == ("alice", "cve.state.set", "audit")
    assert events[0]["changes"]["valid_until"] == [None, "2099-01-01"]
    assert unknown.status_code == 404


def test_targets_and_bulk_api():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    with _api(CveManager(db)) as client:
        targets = client.get("/api/v1/cves/targets").json()
        created = client.post(
            "/api/v1/cves/bulk",
            json=[{"cve_id": "CVE-2026-0001", "configurations": [nvd_configuration(IOSXE_1794A)]}],
        ).json()
    assert [t["cpe"] for t in targets] == ["cpe:2.3:o:cisco:ios_xe"]
    assert created[0]["applicability"] == "affected"


class _Jobs:
    """Jobs as the sync endpoint sees them: one active sync, or none."""

    def __init__(self, active: JobResponse | None = None):
        self.active = active
        self.enqueued = []

    def list_jobs(self, *, type, state, limit):
        found = self.active is not None and (type, state) == (self.active.type, self.active.state)
        return SimpleNamespace(items=[self.active] if found else [])

    def get(self, job_id):
        return self.active

    def enqueue(self, job_type, payload, *, created_by):
        self.enqueued.append((job_type, payload, created_by))
        return job(job_type, payload.model_dump(mode="json"), created_by=created_by)


def job(job_type="acex.cve.sync", data=None, state="queued", created_by="alice"):
    return JobResponse.model_validate(
        {
            "id": 18,
            "type": job_type,
            "data": data or {},
            "state": state,
            "created_by": created_by,
            "created_at": "2026-01-01T00:00:00Z",
        }
    )


def _sync_api(jobs):
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(cves=None, jobs=jobs)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "alice"}
    return TestClient(app)


def test_sync_api_queues_a_sync_of_the_inventory_without_a_body():
    jobs = _Jobs()
    with _sync_api(jobs) as client:
        response = client.post("/api/v1/cves/sync")

    assert response.status_code == 202
    [(job_type, payload, created_by)] = jobs.enqueued
    assert (job_type, payload.targets, created_by) == ("acex.cve.sync", None, "alice")


def test_sync_api_answers_the_sync_under_way_instead_of_starting_another():
    jobs = _Jobs(active=job(state="running"))
    with _sync_api(jobs) as client:
        response = client.post("/api/v1/cves/sync", json={"targets": ["cpe:2.3:o:cisco:ios_xe"]})

    assert response.status_code == 200
    assert (response.json()["id"], response.json()["state"]) == (18, "running")
    assert jobs.enqueued == []


def test_targets_say_when_each_was_last_synced_and_a_sync_is_never_taken_back():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    manager = CveManager(db)
    assert manager.targets()[0].last_synced is None
    later = datetime(2026, 12, 3, 12, tzinfo=UTC)

    with _api(manager) as client:
        for moment in (later, later - timedelta(hours=1)):
            response = client.put(
                "/api/v1/cves/targets/synced", json={"cpe": "cpe:2.3:o:cisco:ios_xe", "synced_at": moment.isoformat()}
            )
            assert response.status_code == 204
        targets = client.get("/api/v1/cves/targets").json()

    assert datetime.fromisoformat(targets[0]["last_synced"]) == later


def test_a_cve_listed_as_exploited_reopens_a_decision_not_to_act():
    db = _Db()
    manager = CveManager(db)
    [dismissed, remediated] = manager.bulk_create([cve("CVE-2026-0001"), cve("CVE-2026-0002")])
    manager.set_state(dismissed.id, rationale("not_applicable"), "bob")
    manager.set_state(remediated.id, rationale("remediate"), "bob")

    manager.bulk_create([cve("CVE-2026-0001", kev_added="2026-12-01"), cve("CVE-2026-0002", kev_added="2026-12-01")])

    assert manager.get(dismissed.id).handling == "untriaged"
    assert "exploited" in manager.events(dismissed.id)[0].message
    assert manager.get(remediated.id).handling == "remediate"


def test_every_decision_is_in_the_audit_log():
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001")])
    manager.set_state(item.id, rationale("remediate"), "alice")
    manager.set_state(item.id, CveStateUpdate(), "bob")

    page = AuditLog(db).query(action="cve.")

    assert [(e.actor, e.action, e.subject_label) for e in page.items] == [
        ("bob", "cve.state.set", "CVE-2026-0001"),
        ("alice", "cve.state.set", "CVE-2026-0001"),
    ]
    assert page.items[0].changes["assessment"] == ["remediate", None]
    assert page.items[0].summary == "bob set CVE-2026-0001 untriaged"
    assert AuditLog(db).query(actor="alice").total == 1


@pytest.mark.parametrize(("assessment", "expected"), [("exception", 403), ("not_applicable", 200), ("remediate", 200)])
def test_an_exception_needs_its_permission(monkeypatch, assessment, expected):
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001")])
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(cves=manager)))
    app.dependency_overrides[_auth.get_current_user] = lambda: {
        "preferred_username": "carol",
        "resource_access": {"acex": {"roles": ["vulnerabilities.write"]}},
    }
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    monkeypatch.setattr(_auth, "AUTHZ_MODE", "enforce")

    with TestClient(app) as client:
        response = client.put(
            f"/api/v1/cves/{item.id}/state",
            json=rationale(assessment, date(2099, 1, 1) if assessment == "exception" else None).model_dump(mode="json"),
        )

    assert response.status_code == expected


def test_a_product_people_add_is_fetched_besides_the_inventory_and_only_it_can_be_removed():
    db = _Db()
    db.add_asset("cisco", "cisco_iosxe", "17.9.4a", hostname="sw1")
    with _api(CveManager(db)) as client:
        added = client.post("/api/v1/cves/targets", json={"cpe": " CPE:2.3:o:Cisco:IOS_XE_SD-WAN "})
        again = client.post("/api/v1/cves/targets", json={"cpe": "cpe:2.3:o:cisco:ios_xe_sd-wan"})
        of_inventory = client.post("/api/v1/cves/targets", json={"cpe": "cpe:2.3:o:cisco:ios_xe"})
        with_version = client.post("/api/v1/cves/targets", json={"cpe": "cpe:2.3:o:cisco:ios_xe:17.9.4a"})
        targets = client.get("/api/v1/cves/targets").json()
        remove_inventory = client.delete("/api/v1/cves/targets", params={"cpe": "cpe:2.3:o:cisco:ios_xe"})
        removed = client.delete("/api/v1/cves/targets", params={"cpe": "cpe:2.3:o:cisco:ios_xe_sd-wan"})
        after = client.get("/api/v1/cves/targets").json()

    assert added.status_code == 201
    assert (added.json()["cpe"], added.json()["source"], added.json()["added_by"]) == (
        "cpe:2.3:o:cisco:ios_xe_sd-wan",
        "manual",
        "alice",
    )
    assert (again.status_code, of_inventory.status_code, with_version.status_code) == (409, 409, 422)
    assert [(t["cpe"], t["source"]) for t in targets] == [
        ("cpe:2.3:o:cisco:ios_xe", "inventory"),
        ("cpe:2.3:o:cisco:ios_xe_sd-wan", "manual"),
    ]
    assert (remove_inventory.status_code, removed.status_code) == (404, 204)
    assert [t["cpe"] for t in after] == ["cpe:2.3:o:cisco:ios_xe"]
    assert [e.action for e in AuditLog(db).query(action="cve.target").items] == [
        "cve.target.removed",
        "cve.target.added",
    ]


def test_a_product_added_that_the_inventory_comes_to_run_is_listed_once():
    db = _Db()
    manager = CveManager(db)
    manager.add_target(CveTargetCreate(cpe="cpe:2.3:o:juniper:junos"), "alice")
    db.add_asset("juniper", "juniper_junos", "22.4R1", model="MX204", hostname="mx1")

    assert [(t.cpe, t.source) for t in manager.targets()] == [("cpe:2.3:o:juniper:junos", "inventory")]


def test_backlog_false_is_the_rest_also_for_a_decision_without_a_date():
    db = _Db()
    manager = CveManager(db)
    [undated, untouched] = manager.bulk_create([cve("CVE-2026-0001"), cve("CVE-2026-0002")])
    manager.set_state(undated.id, rationale("not_applicable"), "bob")

    assert manager.query(backlog=True).total == 0
    assert {i.cve_id for i in manager.query(backlog=False).items} == {"CVE-2026-0001", "CVE-2026-0002"}
    assert manager.get(undated.id).backlog is False


def test_saving_an_expired_decision_again_with_the_same_date_notes_it_once():
    db = _Db()
    manager = CveManager(db)
    [item] = manager.bulk_create([cve("CVE-2026-0001")])
    tomorrow = datetime.now(UTC).date() + timedelta(days=1)
    manager.set_state(item.id, rationale("exception", tomorrow), "alice")
    pass_valid_until(db, item.id)
    manager.get(item.id)

    passed = datetime.now(UTC).date() - timedelta(days=1)
    explained = CveStateUpdate(assessment="exception", valid_until=passed, rationale="still waiting")
    manager.set_state(item.id, explained, "alice")
    manager.get(item.id)

    assert len([e for e in manager.events(item.id) if e.kind == "expired"]) == 1


def test_a_product_added_is_removed_by_the_spelling_it_was_added_with_but_not_while_the_inventory_runs_it():
    db = _Db()
    manager = CveManager(db)
    manager.add_target(CveTargetCreate(cpe="CPE:2.3:O:Cisco:IOS_XE_SD-WAN"), "alice")
    manager.add_target(CveTargetCreate(cpe="cpe:2.3:o:juniper:junos"), "alice")
    db.add_asset("juniper", "juniper_junos", "22.4R1", model="MX204", hostname="mx1")

    assert manager.remove_target(" CPE:2.3:o:Cisco:IOS_XE_SD-WAN ", "alice") is True
    assert manager.remove_target("cpe:2.3:o:juniper:junos", "alice") is False
    assert manager.remove_target("not a cpe", "alice") is False
    assert [t.cpe for t in manager.targets()] == ["cpe:2.3:o:juniper:junos"]


@pytest.fixture
def key_api():
    db = _Db()
    encryption_key = Fernet.generate_key().decode()
    cm = CredentialManager(db, encryption_key)
    engine = SimpleNamespace(cves=CveManager(db), credential_manager=cm)
    app = FastAPI()
    app.include_router(create_router(engine))
    app.dependency_overrides[_auth.get_current_user] = lambda: {"sub": "worker"}
    with TestClient(app) as client:
        yield client, engine, db, encryption_key


def test_nvd_key_round_trip_is_encrypted_persistent_and_not_echoed(key_api):
    client, engine, db, encryption_key = key_api
    response = client.get("/api/v1/cves/api_key")
    assert response.status_code == 200
    assert response.json() is None
    assert response.headers["cache-control"] == "no-store"

    saved = client.put("/api/v1/cves/api_key", json={"api_key": "test-nvd-key"})
    assert saved.status_code == 204
    assert saved.content == b""
    with Session(db.engine) as session:
        fields = session.exec(select(CredentialField)).all()
        assert len(fields) == 1
        assert fields[0].field_value != "test-nvd-key"
        assert Fernet(encryption_key.encode()).decrypt(fields[0].field_value.encode()) == b"test-nvd-key"

    # Rebuild the manager to prove the key is not just cached in memory.
    engine.credential_manager = CredentialManager(db, encryption_key)
    response = client.get("/api/v1/cves/api_key")
    assert response.status_code == 200
    assert response.json() == "test-nvd-key"
    assert response.headers["cache-control"] == "no-store"
    assert engine.credential_manager.query()[0].fields[0].field_value is None

    assert client.put("/api/v1/cves/api_key", json={"api_key": "replacement"}).status_code == 204
    assert client.get("/api/v1/cves/api_key").json() == "replacement"
    assert len(engine.credential_manager.query()) == 1

    for _ in range(2):
        deleted = client.delete("/api/v1/cves/api_key")
        assert deleted.status_code == 204
        assert deleted.content == b""
    assert client.get("/api/v1/cves/api_key").json() is None
    with Session(db.engine) as session:
        assert session.exec(select(CredentialField)).all() == []


@pytest.mark.parametrize("payload", [{}, {"api_key": ""}, {"api_key": " \n "}, {"api_key": None}])
def test_nvd_key_rejects_empty_values_without_changing_the_key(key_api, payload):
    client, *_ = key_api
    client.put("/api/v1/cves/api_key", json={"api_key": "kept"})
    assert client.put("/api/v1/cves/api_key", json=payload).status_code == 422
    assert client.get("/api/v1/cves/api_key").json() == "kept"


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_nvd_key_requires_authentication_even_on_a_standalone_router(monkeypatch, method):
    monkeypatch.setattr(_auth, "OIDC_ISSUER_URL", "https://idp.example")
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(cves=None)))
    with TestClient(app) as client:
        response = client.request(method, "/api/v1/cves/api_key", json={"api_key": "unused"})
    assert response.status_code == 401


def test_nvd_key_ignores_other_credentials_with_the_same_prefix(key_api):
    client, engine, *_ = key_api
    engine.credential_manager.create(
        CredentialCreate(
            name="acex.cve.nvd.other",
            credential_type="token",
            fields={"token": "unrelated"},
        )
    )
    assert client.get("/api/v1/cves/api_key").json() is None
    assert client.delete("/api/v1/cves/api_key").status_code == 204
    assert len(engine.credential_manager.query()) == 1


def test_nvd_key_rejects_a_conflicting_credential(key_api):
    client, engine, *_ = key_api
    engine.credential_manager.create(
        CredentialCreate(
            name="acex.cve.nvd",
            credential_type="userpass",
            fields={"password": "unrelated"},
        )
    )
    for method in ("GET", "PUT", "DELETE"):
        response = client.request(method, "/api/v1/cves/api_key", json={"api_key": "new"})
        assert response.status_code == 409
    assert len(engine.credential_manager.query()) == 1
