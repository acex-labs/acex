"""Kubernetes inventory persistence and agent manifest behavior."""

import pytest
from acex.database import Connection, DatabaseManager
from acex.kubernetes.cluster_manager import KubernetesAgentManager, KubernetesClusterManager
from acex.models.kubernetes import KubernetesContainer, KubernetesWorkload
from acex_devkit.models.kubernetes import (
    KubernetesAgentCreate,
    KubernetesAgentUpdate,
    KubernetesClusterCreate,
    KubernetesSnapshot,
)
from fastapi import HTTPException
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
