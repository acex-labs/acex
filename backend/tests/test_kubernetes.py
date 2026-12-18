"""Kubernetes inventory persistence and agent manifest behavior."""

from types import SimpleNamespace

import pytest
import yaml
from acex.api import auth as api_auth
from acex.api.routers import credentials, kubernetes
from acex.credentials.credential_manager import CredentialManager
from acex.database import Connection, DatabaseManager
from acex.kubernetes.cluster_manager import KubernetesAgentManager, KubernetesClusterManager
from acex.models.kubernetes import KubernetesContainer, KubernetesWorkload
from acex_devkit.models.credential import CredentialCreate
from acex_devkit.models.kubernetes import (
    KubernetesAgentCreate,
    KubernetesAgentUpdate,
    KubernetesClusterCreate,
    KubernetesSnapshot,
)
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select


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
    return db, KubernetesClusterManager(db), KubernetesAgentManager(db)


def test_agent_token_only_returns_the_assigned_cluster_kubeconfig(inventory, monkeypatch):
    db, clusters, agents = inventory
    cm = CredentialManager(db, Fernet.generate_key())
    kubeconfig = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "default",
        "contexts": [{"name": "default", "context": {"cluster": "default", "user": "default"}}],
        "clusters": [
            {
                "name": "default",
                "cluster": {
                    "server": "https://k3s-1:6443",
                    "certificate-authority-data": "Y2E=",
                },
            }
        ],
        "users": [
            {
                "name": "default",
                "user": {
                    "client-certificate-data": "Y2VydA==",
                    "client-key-data": "a2V5",
                },
            }
        ],
    }
    contents = yaml.safe_dump(kubeconfig)
    cred = cm.create(CredentialCreate(name="k3s", credential_type="kubeconfig", fields={"kubeconfig": contents}))
    agent = agents.create(KubernetesAgentCreate(name="collector"))
    cluster = clusters.create_cluster(KubernetesClusterCreate(name="k3s"))
    engine = SimpleNamespace(
        kubernetes=clusters,
        kubernetes_agents=agents,
        credential_manager=cm,
        kubernetes_components=clusters.components,
        kubernetes_version_checker=None,
    )
    monkeypatch.setattr(api_auth, "OIDC_ISSUER_URL", None)
    monkeypatch.setattr(api_auth, "_DEV_MODE", True)
    app = FastAPI(dependencies=[Depends(api_auth.get_current_user)])
    app.include_router(kubernetes.create_router(engine))
    app.include_router(credentials.create_router(engine))
    api = TestClient(app)
    base = "/api/v1/kubernetes"
    path = f"{base}/agents/{agent.id}/clusters/{cluster.id}/kubeconfig"
    assert api.get(path, headers={"Authorization": "Bearer unset"}).status_code == 401
    rejected = api.patch(f"{base}/agents/{agent.id}", json={"token_credential_id": cred.id})
    assert rejected.status_code == 422
    issued = api.post(f"{base}/agents/{agent.id}/token")
    assert issued.status_code == 201
    assert issued.headers["Cache-Control"] == "no-store"
    token, token_credential = issued.json()["token"], issued.json()["credential_id"]
    assert api.get(f"{base}/agents/{agent.id}").json()["token_credential_id"] == token_credential
    assert api.get(f"/api/v1/inventory/credentials/{token_credential}/secret").json()["fields"]["token"] == token
    auth = {"Authorization": f"Bearer {token}"}
    assert api.get(path).status_code == 401
    assert api.get(path, headers={"Authorization": "Bearer wrong"}).status_code == 401
    agent_clusters = f"{base}/agents/{agent.id}/clusters"
    assert api.get(agent_clusters).status_code == 401
    assert api.get(agent_clusters, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert api.get(path, headers=auth).status_code == 403

    assigned = api.patch(f"{base}/clusters/{cluster.id}", json={"agent_id": agent.id, "credential_id": cred.id})
    assert assigned.status_code == 200
    assert assigned.json()["credential_id"] == cred.id
    assert contents not in assigned.text
    assert api.get(f"/api/v1/inventory/credentials/{cred.id}/secret").status_code == 403
    assert api.get(f"/api/v1/inventory/credentials/{cred.id}").json()["fields"][0]["field_value"] is None
    response = api.get(path, headers=auth)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["kubeconfig"] == contents
    manifest = api.get(agent_clusters, headers=auth)
    assert manifest.status_code == 200
    assert manifest.json()["cluster_ids"] == [cluster.id]
    assert manifest.json()["interval_seconds"] == agent.interval_seconds
    snapshot = f"{base}/agents/{agent.id}/clusters/{cluster.id}/snapshot"
    assert api.put(snapshot, json={"nodes": []}).status_code == 401
    assert api.put(snapshot, headers=auth, json={"nodes": [{"name": "worker"}]}).json()["node_count"] == 1

    for unsafe in ({"exec": {"command": "ignored"}}, {"client-key": "/not-a-real-file"}):
        user = kubeconfig["users"][0]["user"]
        user.update(unsafe)
        endpoint = f"/api/v1/inventory/credentials/{cred.id}"
        rejected = api.patch(endpoint, json={"fields": {"kubeconfig": yaml.safe_dump(kubeconfig)}})
        assert rejected.status_code == 422
        assert rejected.json()["detail"].startswith("Use a single-context HTTPS kubeconfig")
        user.pop(next(iter(unsafe)))

    assert api.patch(f"{base}/clusters/{cluster.id}", json={"credential_id": None}).status_code == 200
    assert api.get(path, headers=auth).status_code == 404
    own = api.post(
        "/api/v1/inventory/credentials",
        json={"name": "own-token", "credential_type": "token", "fields": {"token": "own-agent-token"}},
    ).json()
    assert api.patch(f"{base}/agents/{agent.id}", json={"token_credential_id": own["id"]}).status_code == 200
    assert api.get(path, headers=auth).status_code == 401
    assert api.get(path, headers={"Authorization": "Bearer own-agent-token"}).status_code == 404


def test_snapshot_replaces_previous_inventory_and_parses_image_references(inventory):
    db, manager, _ = inventory
    cluster = manager.create_cluster(KubernetesClusterCreate(name="dev"))
    manager.replace_snapshot(
        cluster.id,
        KubernetesSnapshot(
            kubernetes_version="v1.32.0",
            nodes=[{"name": "worker-1", "ready": True}],
            workloads=[
                {
                    "namespace": "system",
                    "kind": "Deployment",
                    "name": "gateway",
                    "containers": [
                        {"name": "tagged", "image": "example/gateway:1.2.3"},
                        {"name": "digest", "image": "example/sidecar@sha256:0123"},
                        {"name": "registry", "image": "registry:5000/example/agent:4.5"},
                    ],
                },
                {
                    "namespace": "apps",
                    "kind": "StatefulSet",
                    "name": "old-workload",
                },
            ],
        ),
    )

    workload = manager.list_workloads(cluster.id, namespace="system", kind="Deployment")[0]
    assert [(item.image_repository, item.image_tag, item.image_digest) for item in workload.containers] == [
        ("example/gateway", "1.2.3", None),
        ("example/sidecar", None, "sha256:0123"),
        ("registry:5000/example/agent", "4.5", None),
    ]

    result = manager.replace_snapshot(
        cluster.id,
        KubernetesSnapshot(
            kubernetes_version="v1.33.1",
            nodes=[{"name": "worker-2", "ready": True}],
            workloads=[{"namespace": "apps", "kind": "Deployment", "name": "new-workload"}],
        ),
    )

    assert result.kubernetes_version == "v1.33.1"
    assert result.node_count == 1
    assert result.workload_count == 1
    assert [row.name for row in manager.list_workloads(cluster.id)] == ["new-workload"]
    with Session(db.engine) as session:
        assert session.exec(select(KubernetesContainer)).all() == []
        assert [row.name for row in session.exec(select(KubernetesWorkload)).all()] == ["new-workload"]


def test_failed_snapshot_rolls_back_existing_inventory(inventory):
    _, manager, _ = inventory
    cluster = manager.create_cluster(KubernetesClusterCreate(name="dev"))
    manager.replace_snapshot(
        cluster.id,
        KubernetesSnapshot(workloads=[{"namespace": "apps", "kind": "Deployment", "name": "preserved"}]),
    )

    with pytest.raises(HTTPException) as error:
        manager.replace_snapshot(
            cluster.id,
            KubernetesSnapshot(
                workloads=[
                    {
                        "namespace": "apps",
                        "kind": "Deployment",
                        "name": "invalid",
                        "containers": [{"name": "bad", "image": "@sha256:0123"}],
                    }
                ]
            ),
        )

    assert error.value.status_code == 422
    assert [row.name for row in manager.list_workloads(cluster.id)] == ["preserved"]


def test_unknown_cluster_snapshot_returns_404(inventory):
    _, manager, _ = inventory

    with pytest.raises(HTTPException) as error:
        manager.replace_snapshot(999, KubernetesSnapshot())

    assert error.value.status_code == 404


def test_agent_manifest_contains_assigned_clusters_and_updates_revision(inventory):
    _, clusters, agents = inventory
    cluster = clusters.create_cluster(KubernetesClusterCreate(name="dev"))
    agent = agents.create(KubernetesAgentCreate(name="cluster-agent", cluster_ids=[cluster.id]))

    manifest = agents.manifest(agent.id)
    updated = agents.update(agent.id, KubernetesAgentUpdate(cluster_ids=[]))

    assert manifest.cluster_ids == [cluster.id]
    assert updated.cluster_ids == []
    assert updated.config_revision == agent.config_revision + 1


def test_migration_creates_kubernetes_tables_and_indexes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = DatabaseManager(Connection(backend="sqlite", dbname="kubernetes.db"))

    db.upgrade()

    from sqlalchemy import inspect

    inspector = inspect(db.connection.engine)
    table_names = set(inspector.get_table_names())
    assert {
        "kubernetes_cluster",
        "kubernetes_node",
        "kubernetes_workload",
        "kubernetes_container",
        "kubernetes_agent",
        "kubernetes_agent_cluster_link",
        "kubernetes_component",
        "kubernetes_component_policy",
        "kubernetes_version_check",
    } <= table_names
    assert "uq_kubernetes_workload_identity" in {
        constraint["name"] for constraint in inspector.get_unique_constraints("kubernetes_workload")
    }
