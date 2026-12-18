"""Collect only the Kubernetes fields ACEX stores; never read container environment or arguments."""

import os

from kubernetes import client, config
from kubernetes.utils.quantity import parse_quantity


def _load_config() -> None:
    mode = os.environ.get("ACEX_K8S_MODE", "in-cluster").lower()
    kubeconfig = os.environ.get("KUBECONFIG")
    if mode == "kubeconfig" or kubeconfig:
        config.load_kube_config(config_file=kubeconfig)
    elif mode == "in-cluster":
        config.load_incluster_config()
    else:
        raise ValueError("ACEX_K8S_MODE must be 'in-cluster' or 'kubeconfig'")


class KubernetesCollector:
    def __init__(self):
        _load_config()
        self.core = client.CoreV1Api()
        self.apps = client.AppsV1Api()
        self.batch = client.BatchV1Api()
        self.version = client.VersionApi()

    def snapshot(self) -> dict:
        nodes = self.core.list_node().items
        deployments = self.apps.list_deployment_for_all_namespaces().items
        stateful_sets = self.apps.list_stateful_set_for_all_namespaces().items
        daemon_sets = self.apps.list_daemon_set_for_all_namespaces().items
        cron_jobs = self.batch.list_cron_job_for_all_namespaces().items
        workloads = [
            *(
                self._workload(item, "Deployment", item.spec.replicas, item.status.ready_replicas)
                for item in deployments
            ),
            *(
                self._workload(item, "StatefulSet", item.spec.replicas, item.status.ready_replicas)
                for item in stateful_sets
            ),
            *(
                self._workload(item, "DaemonSet", item.status.desired_number_scheduled, item.status.number_ready)
                for item in daemon_sets
            ),
            *(self._cron_job(item) for item in cron_jobs),
        ]
        return {
            "kubernetes_version": self.version.get_code().git_version,
            "nodes": [self._node(item) for item in nodes],
            "workloads": workloads,
        }

    @staticmethod
    def _node(node) -> dict:
        status = node.status
        capacity = status.capacity or {}
        labels = node.metadata.labels or {}
        role_prefix = "node-role.kubernetes.io/"
        roles = sorted({key[len(role_prefix) :] for key in labels if key.startswith(role_prefix)})
        if labels.get("kubernetes.io/role"):
            roles.append(labels["kubernetes.io/role"])
        memory = capacity.get("memory")
        memory_bytes = int(parse_quantity(memory)) if memory is not None else None
        ready = any(condition.type == "Ready" and condition.status == "True" for condition in status.conditions or [])
        return {
            "name": node.metadata.name,
            "roles": sorted(set(roles)),
            "kubelet_version": status.node_info.kubelet_version,
            "os_image": status.node_info.os_image,
            "kernel_version": status.node_info.kernel_version,
            "container_runtime": status.node_info.container_runtime_version,
            "architecture": status.node_info.architecture,
            "ready": ready,
            "cpu_capacity": capacity.get("cpu"),
            "memory_capacity_bytes": memory_bytes,
            "labels": labels,
        }

    @classmethod
    def _workload(cls, item, kind: str, desired, ready) -> dict:
        template = item.spec.template
        labels = item.metadata.labels or {}
        return {
            "namespace": item.metadata.namespace,
            "kind": kind,
            "name": item.metadata.name,
            "replicas_desired": desired,
            "replicas_ready": ready,
            "labels": labels,
            "helm_chart": labels.get("helm.sh/chart"),
            "helm_release": labels.get("app.kubernetes.io/instance"),
            "containers": cls._containers(template.spec),
        }

    @classmethod
    def _cron_job(cls, item) -> dict:
        job_template = item.spec.job_template.spec.template
        labels = item.metadata.labels or {}
        return {
            "namespace": item.metadata.namespace,
            "kind": "CronJob",
            "name": item.metadata.name,
            "replicas_desired": None,
            "replicas_ready": None,
            "labels": labels,
            "helm_chart": labels.get("helm.sh/chart"),
            "helm_release": labels.get("app.kubernetes.io/instance"),
            "containers": cls._containers(job_template.spec),
        }

    @staticmethod
    def _containers(pod_spec) -> list[dict]:
        # Container env, args, mounts, and annotations are intentionally not inspected.
        return [{"name": container.name, "image": container.image} for container in pod_spec.containers or []]


__all__ = ["KubernetesCollector"]
