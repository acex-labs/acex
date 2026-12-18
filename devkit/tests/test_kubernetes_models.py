import pytest
from acex_devkit.models.kubernetes import KubernetesSnapshot
from pydantic import ValidationError


def test_snapshot_validates_nested_node_and_workload_data():
    snapshot = KubernetesSnapshot.model_validate(
        {
            "kubernetes_version": "v1.32.0",
            "nodes": [{"name": "worker-1", "ready": True}],
            "workloads": [
                {
                    "namespace": "apps",
                    "kind": "Deployment",
                    "name": "gateway",
                    "containers": [{"name": "gateway", "image": "example/gateway:1.2.3"}],
                }
            ],
        }
    )

    assert snapshot.nodes[0].name == "worker-1"
    assert snapshot.workloads[0].containers[0].image == "example/gateway:1.2.3"


def test_snapshot_rejects_workload_kinds_outside_the_inventory_contract():
    with pytest.raises(ValidationError):
        KubernetesSnapshot.model_validate(
            {"workloads": [{"namespace": "apps", "kind": "Pod", "name": "gateway"}]}
        )
