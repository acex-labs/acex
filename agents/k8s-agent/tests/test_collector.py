from types import SimpleNamespace

import httpx
import pytest
from acex_k8s_agent import main
from acex_k8s_agent.collector import KubernetesCollector


def test_agent_token_fetches_assigned_kubeconfig_and_submits_inventory(monkeypatch):
    path = "/api/v1/kubernetes/agents/1"
    requests = []

    def handle_request(request):
        requests.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer fake-token"
        if request.method == "GET" and request.url.path == f"{path}/clusters":
            return httpx.Response(200, json={"cluster_ids": [2, 3], "interval_seconds": 45})
        if request.method == "GET":
            return httpx.Response(200, json={"kubeconfig": "fixture", "interval_seconds": 45})
        assert request.read() == b'{"nodes":[]}'
        return httpx.Response(200, json={})

    make_client = httpx.Client
    monkeypatch.setattr(
        main.httpx, "Client", lambda **kwargs: make_client(transport=httpx.MockTransport(handle_request), **kwargs)
    )

    def collector(kubeconfig):
        assert kubeconfig == "fixture"
        return SimpleNamespace(snapshot=lambda: {"nodes": []})

    class EndPoll(Exception):
        pass

    def sleep(seconds):
        assert seconds == 45
        raise EndPoll

    monkeypatch.delenv("ACEX_K8S_INTERVAL", raising=False)
    monkeypatch.setattr(main, "KubernetesCollector", collector)
    monkeypatch.setattr(main.time, "sleep", sleep)
    with pytest.raises(EndPoll):
        main._run_with_agent_token("http://localhost:8080", 1, "fake-token")
    assert requests[0] == ("GET", f"{path}/clusters")
    assert sorted(requests[1:]) == sorted(
        [
            ("GET", f"{path}/clusters/2/kubeconfig"),
            ("PUT", f"{path}/clusters/2/snapshot"),
            ("GET", f"{path}/clusters/3/kubeconfig"),
            ("PUT", f"{path}/clusters/3/snapshot"),
        ]
    )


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

    manifest = yaml.safe_load_all((Path(__file__).parents[1] / "deploy" / "rbac.yaml").read_text())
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
