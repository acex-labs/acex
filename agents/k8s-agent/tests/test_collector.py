from types import SimpleNamespace

from acex_k8s_agent.collector import KubernetesCollector


def test_node_collects_read_only_inventory_fields():
    node = SimpleNamespace(
        status=SimpleNamespace(
            capacity={"cpu": "4", "memory": "2Gi"},
            node_info=SimpleNamespace(
                kubelet_version="v1.30.0",
                os_image="Linux",
                kernel_version="6.1",
                container_runtime_version="containerd://1.7",
                architecture="amd64",
            ),
            conditions=[SimpleNamespace(type="Ready", status="True")],
        ),
        metadata=SimpleNamespace(
            name="worker-1",
            labels={"node-role.kubernetes.io/worker": "", "region": "west"},
        ),
    )

    result = KubernetesCollector._node(node)

    assert result == {
        "name": "worker-1",
        "roles": ["worker"],
        "kubelet_version": "v1.30.0",
        "os_image": "Linux",
        "kernel_version": "6.1",
        "container_runtime": "containerd://1.7",
        "architecture": "amd64",
        "ready": True,
        "cpu_capacity": "4",
        "memory_capacity_bytes": 2 * 1024**3,
        "labels": {"node-role.kubernetes.io/worker": "", "region": "west"},
    }


def test_workload_collection_includes_images_but_not_container_configuration():
    container = SimpleNamespace(name="api", image="example/api:1.2.3")
    pod_spec = SimpleNamespace(containers=[container])
    item = SimpleNamespace(
        metadata=SimpleNamespace(
            namespace="apps",
            name="api",
            labels={"helm.sh/chart": "api-1.2.3", "app.kubernetes.io/instance": "api"},
        ),
        spec=SimpleNamespace(
            replicas=2,
            template=SimpleNamespace(spec=pod_spec),
        ),
        status=SimpleNamespace(ready_replicas=2),
    )

    result = KubernetesCollector._workload(item, "Deployment", 2, 2)

    assert result["containers"] == [{"name": "api", "image": "example/api:1.2.3"}]
    assert result["helm_chart"] == "api-1.2.3"
    assert "env" not in result["containers"][0]


def test_rbac_grants_only_inventory_reads():
    from pathlib import Path

    import yaml

    manifest = yaml.safe_load_all(
        (Path(__file__).parents[1] / "deploy" / "rbac.yaml").read_text()
    )
    documents = list(manifest)
    role = next(document for document in documents if document["kind"] == "ClusterRole")

    assert role["rules"] == [
        {"apiGroups": [""], "resources": ["nodes", "namespaces", "pods"], "verbs": ["get", "list", "watch"]},
        {
            "apiGroups": ["apps"],
            "resources": ["deployments", "statefulsets", "daemonsets"],
            "verbs": ["get", "list", "watch"],
        },
        {"apiGroups": ["batch"], "resources": ["cronjobs"], "verbs": ["get", "list", "watch"]},
        {"nonResourceURLs": ["/version"], "verbs": ["get"]},
    ]
