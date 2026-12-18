"""Kubernetes component matching, version sources and target selection."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
import truststore
from acex.kubernetes import version_checker as checker_module
from acex.kubernetes.cluster_manager import KubernetesClusterManager
from acex.kubernetes.component_manager import KubernetesComponentManager
from acex.kubernetes.version_checker import KubernetesVersionChecker
from acex.kubernetes.version_sources import _shared as source_http
from acex.kubernetes.version_sources import endoflife as endoflife_source
from acex.kubernetes.version_sources import github_releases as github_source
from acex.kubernetes.version_sources.endoflife import EndOfLife
from acex.kubernetes.version_sources.github_releases import GitHubReleases
from acex.kubernetes.version_sources.helm_index import HelmIndex
from acex.models.kubernetes import KubernetesVersionCheck
from acex_devkit.models.kubernetes import (
    KubernetesClusterCreate,
    KubernetesComponentCreate,
    KubernetesComponentPolicyCreate,
    KubernetesSnapshot,
    KubernetesVersionStatus,
)
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


@pytest.fixture
def inventory():
    db = _Db()
    components = KubernetesComponentManager(db)
    clusters = KubernetesClusterManager(db, components)
    checker = KubernetesVersionChecker(db, components)
    return db, components, clusters, checker


def test_github_source_skips_drafts_and_prereleases_by_default(monkeypatch):
    monkeypatch.setattr(
        github_source,
        "get_json",
        lambda *_args, **_kwargs: [
            {"tag_name": "v2.0.0-beta.1", "prerelease": True, "draft": False},
            {"tag_name": "v1.9.9", "prerelease": False, "draft": False, "html_url": "https://example/1.9.9"},
            {"tag_name": "v9.0.0", "prerelease": False, "draft": True},
            {"tag_name": "v1.10.0", "prerelease": False, "draft": False},
        ],
    )

    latest = GitHubReleases().latest({"repo": "example/project", "tag_prefix": "v"}, False)

    assert latest.version == "1.10.0"
    assert latest.source_url == "https://github.com/example/project/releases"


def test_github_source_can_include_prereleases(monkeypatch):
    monkeypatch.setattr(
        github_source,
        "get_json",
        lambda *_args, **_kwargs: [
            {"tag_name": "v1.5.0", "prerelease": False, "draft": False},
            {"tag_name": "v2.0.0-rc.1", "prerelease": True, "draft": False},
        ],
    )

    latest = GitHubReleases().latest({"repo": "example/project", "tag_prefix": "v"}, True)

    assert latest.version == "2.0.0-rc.1"


def test_endoflife_source_uses_newest_supported_cycle_and_cycle_eol(monkeypatch):
    future_eol = date.today() + timedelta(days=30)
    past_eol = date.today() - timedelta(days=30)
    monkeypatch.setattr(
        endoflife_source,
        "get_json",
        lambda _url, **_kwargs: [
            {"cycle": "1.34", "latest": "1.34.1", "eol": False},
            {"cycle": "1.35", "latest": "1.35.1", "eol": future_eol.isoformat()},
            {"cycle": "1.99", "latest": "1.99.0", "eol": past_eol.isoformat()},
        ],
    )

    current = EndOfLife().latest({"product": "kubernetes"}, False)
    selected = EndOfLife().latest({"product": "kubernetes", "cycle": "1.99"}, False)

    assert current.version == "1.35.1"
    assert current.eol_date == future_eol
    assert selected.version == "1.99.0"
    assert selected.eol_date == past_eol


def test_helm_source_uses_highest_stable_chart_version(monkeypatch):
    response = SimpleNamespace(
        text=(
            "entries:\n"
            "  example:\n"
            "    - version: 1.2.0\n"
            "    - version: 2.0.0-rc.1\n"
            "    - version: 1.10.0\n"
        ),
    )
    monkeypatch.setattr("acex.kubernetes.version_sources.helm_index.fetch_source", lambda _url: response)

    latest = HelmIndex().latest({"repo_url": "https://charts.example.com", "chart": "example"}, False)

    assert latest.version == "1.10.0"
    assert latest.source_url == "https://charts.example.com/index.yaml"


@pytest.mark.parametrize("override", [None, "SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_version_source_uses_system_trust_unless_ca_is_configured(monkeypatch, override):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    if override:
        monkeypatch.setenv(override, "/configured/ca")

    def get(url, *, verify, **_kwargs):
        if override:
            assert verify is True
        else:
            assert isinstance(verify, truststore.SSLContext)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: [])

    monkeypatch.setattr(source_http.httpx, "get", get)
    assert source_http.get_json("https://endoflife.date/api/kubernetes.json") == []


@pytest.mark.parametrize(
    ("running", "target", "expected"),
    [
        ([], "1.0", KubernetesVersionStatus.unknown),
        (["1.0"], None, KubernetesVersionStatus.unknown),
        (["n/a"], "1.0", KubernetesVersionStatus.unknown),
        (["custom"], "custom", KubernetesVersionStatus.up_to_date),
        (["v1.2.0"], "1.2.0", KubernetesVersionStatus.up_to_date),
        (["1.2.0"], "1.3.0", KubernetesVersionStatus.behind),
        (["1.4.0"], "1.3.0", KubernetesVersionStatus.ahead),
        (["1.2.0", "1.3.0"], "1.3.0", KubernetesVersionStatus.mixed),
    ],
)
def test_status_compares_versions_and_handles_unknown_and_mixed(running, target, expected):
    assert KubernetesVersionChecker._status(running, target) == expected


def test_from_workload_prefills_a_matching_selector_and_suggestions_are_inventory_aware(inventory):
    _, components, clusters, _ = inventory
    cluster = clusters.create_cluster(KubernetesClusterCreate(name="dev"))
    clusters.replace_snapshot(
        cluster.id,
        KubernetesSnapshot(
            workloads=[
                {
                    "namespace": "gateway-system",
                    "kind": "Deployment",
                    "name": "gateway",
                    "containers": [{"name": "gateway", "image": "docker.io/envoyproxy/gateway:v1.2.3"}],
                }
            ]
        ),
    )
    workload = clusters.list_workloads(cluster.id)[0]

    assert [suggestion.name for suggestion in components.suggestions()] == ["envoy-gateway"]
    created = components.create(KubernetesComponentCreate(name="my-gateway", from_workload_id=workload.id))
    tracked = clusters.list_workloads(cluster.id, tracked=True)

    assert created.match == {
        "namespace": "gateway-system",
        "kind": "Deployment",
        "name": "gateway",
        "container": "gateway",
        "image_repository": "docker.io/envoyproxy/gateway",
    }
    assert len(tracked) == 1
    assert tracked[0].component_name == "my-gateway"
    assert clusters.list_workloads(cluster.id, tracked=False) == []


def test_cluster_golden_overrides_global_and_latest_with_single_golden_per_scope(inventory):
    db, components, clusters, checker = inventory
    first = clusters.create_cluster(KubernetesClusterCreate(name="first"))
    second = clusters.create_cluster(KubernetesClusterCreate(name="second"))
    for cluster in (first, second):
        clusters.replace_snapshot(
            cluster.id,
            KubernetesSnapshot(
                workloads=[
                    {
                        "namespace": "apps",
                        "kind": "Deployment",
                        "name": "api",
                        "containers": [{"name": "api", "image": "example/api:1.2.0"}],
                    }
                ]
            ),
        )
    workload = clusters.list_workloads(first.id)[0]
    component = components.create(
        KubernetesComponentCreate(name="api", from_workload_id=workload.id, match={"name": "api"})
    )
    components.create_policy(
        component.id, KubernetesComponentPolicyCreate(version="1.3.0", golden=True), updated_by="admin"
    )
    components.create_policy(
        component.id,
        KubernetesComponentPolicyCreate(cluster_id=first.id, version="1.1.0", golden=True),
        updated_by="admin",
    )
    with Session(db.engine) as session:
        session.add(KubernetesVersionCheck(component_id=component.id, latest_version="1.4.0"))
        session.commit()

    versions = {
        row.cluster_id: row for row in checker.versions()
        if row.component_id == component.id
    }
    assert (versions[first.id].target_version, versions[first.id].status) == (
        "1.1.0",
        KubernetesVersionStatus.ahead,
    )
    assert (versions[second.id].target_version, versions[second.id].status) == (
        "1.3.0",
        KubernetesVersionStatus.behind,
    )
    with pytest.raises(HTTPException) as error:
        components.create_policy(
            component.id,
            KubernetesComponentPolicyCreate(cluster_id=first.id, version="1.0.0", golden=True),
            updated_by="admin",
        )
    assert error.value.status_code == 409


def test_failed_external_check_keeps_last_version_and_records_the_error(inventory, monkeypatch):
    db, components, _, checker = inventory
    component = components.create(
        KubernetesComponentCreate(
            name="external",
            source_type="github_releases",
            source_ref={"repo": "example/project"},
        )
    )
    with Session(db.engine) as session:
        session.add(KubernetesVersionCheck(component_id=component.id, latest_version="1.2.3"))
        session.commit()

    class _FailedSource:
        def latest(self, *_args, **_kwargs):
            raise RuntimeError("release service unavailable")

    monkeypatch.setitem(checker_module._SOURCES, "github_releases", _FailedSource())
    result = checker.check([component.id])

    assert (result.checked, result.failed) == (0, 1)
    with Session(db.engine) as session:
        row = session.get(KubernetesVersionCheck, component.id)
        assert row.latest_version == "1.2.3"
        assert row.error == "release service unavailable"
