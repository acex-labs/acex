"""Poll Kubernetes and replace the assigned cluster snapshot in ACEX."""

import logging
import os
import sys
import time

import httpx
import yaml
from acex_client.auth import ClientCredentialsAuth
from acex_client.http import RestClient
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException
from urllib3.exceptions import HTTPError

from acex_k8s_agent.collector import KubernetesCollector

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("acex_k8s_agent")


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} must be set")
    return value


def _run_with_agent_token(api_url: str, agent_id: int, token: str) -> None:
    path = f"/kubernetes/agents/{agent_id}"
    interval_override = os.environ.get("ACEX_K8S_INTERVAL")
    interval = max(30, int(interval_override or "300"))
    collectors: dict[int, tuple[str, KubernetesCollector]] = {}
    with httpx.Client(
        base_url=f"{api_url}/api/v1",
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=False,
        timeout=30,
    ) as api:
        while True:
            try:
                manifest = api.get(f"{path}/clusters").raise_for_status().json()
                if not interval_override:
                    interval = max(30, int(manifest["interval_seconds"]))
                cluster_ids = manifest["cluster_ids"]
                assigned_cluster_ids = set(cluster_ids)
                for cluster_id in cluster_ids:
                    cluster_path = f"{path}/clusters/{cluster_id}"
                    try:
                        settings = api.get(f"{cluster_path}/kubeconfig").raise_for_status().json()
                        active_config = collectors.get(cluster_id)
                        if active_config is None or active_config[0] != settings["kubeconfig"]:
                            replacement = KubernetesCollector(settings["kubeconfig"])
                            if active_config is not None:
                                active_config[1].close()
                            collectors[cluster_id] = settings["kubeconfig"], replacement
                        snapshot = collectors[cluster_id][1].snapshot()
                        api.put(f"{cluster_path}/snapshot", json=snapshot).raise_for_status()
                        logger.info(
                            "Updated cluster %s: %s nodes, %s workloads; next poll in %ss",
                            cluster_id,
                            len(snapshot["nodes"]),
                            len(snapshot["workloads"]),
                            interval,
                        )
                    except httpx.HTTPStatusError as exc:
                        logger.warning(
                            "ACEX rejected inventory for Kubernetes cluster %s (HTTP %s); retrying in %ss",
                            cluster_id,
                            exc.response.status_code,
                            interval,
                        )
                    except (
                        httpx.RequestError,
                        ApiException,
                        ConfigException,
                        HTTPError,
                        OSError,
                        ValueError,
                        KeyError,
                        TypeError,
                        yaml.YAMLError,
                    ) as exc:
                        logger.warning(
                            "Could not collect inventory for Kubernetes cluster %s (%s); retrying in %ss",
                            cluster_id,
                            type(exc).__name__,
                            interval,
                        )
                for removed_cluster_id in collectors.keys() - assigned_cluster_ids:
                    collectors.pop(removed_cluster_id)[1].close()
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "ACEX rejected Kubernetes agent %s request (HTTP %s); retrying in %ss",
                    agent_id,
                    exc.response.status_code,
                    interval,
                )
            except (
                httpx.RequestError,
                ValueError,
                KeyError,
                TypeError,
            ) as exc:
                logger.warning(
                "Could not load Kubernetes agent %s configuration (%s); retrying in %ss",
                agent_id,
                    type(exc).__name__,
                    interval,
                )
            time.sleep(interval)


def main() -> None:
    try:
        api_url = _required("ACEX_API_URL").rstrip("/")
        agent_id = int(_required("ACEX_AGENT_ID"))
        if agent_token := os.environ.get("ACEX_K8S_AGENT_TOKEN"):
            _run_with_agent_token(api_url, agent_id, agent_token)
            return
        cluster_id = int(_required("ACEX_K8S_CLUSTER_ID"))
        client_id = _required("ACEX_CLIENT_ID")
        client_secret = _required("ACEX_CLIENT_SECRET")
        issuer_url = _required("ACEX_ISSUER_URL")
    except ValueError as exc:
        logger.error("%s", exc)
        sys.exit(1)

    verify_ssl = os.environ.get("ACEX_VERIFY_SSL", "true").lower() != "false"
    auth = ClientCredentialsAuth(client_id, client_secret, issuer_url, verify_ssl)
    api = RestClient(f"{api_url}/api/v1", auth, verify=verify_ssl, timeout=30)
    collector = KubernetesCollector()
    interval_override = os.environ.get("ACEX_K8S_INTERVAL")

    logger.info("Starting read-only Kubernetes agent %s for cluster %s", agent_id, cluster_id)
    while True:
        try:
            manifest = api.request("GET", f"/kubernetes/agents/{agent_id}/manifest")
            if cluster_id not in manifest["cluster_ids"]:
                raise RuntimeError(f"cluster {cluster_id} is not assigned to Kubernetes agent {agent_id}")
            snapshot = collector.snapshot()
            api.request("PUT", f"/kubernetes/clusters/{cluster_id}/snapshot", json=snapshot)
            interval = int(interval_override) if interval_override else int(manifest["interval_seconds"])
            logger.info(
                "Updated cluster %s: %s nodes, %s workloads; next poll in %ss",
                cluster_id,
                len(snapshot["nodes"]),
                len(snapshot["workloads"]),
                interval,
            )
        except Exception:
            logger.exception("Could not submit Kubernetes snapshot; retrying after the polling interval")
            interval = int(interval_override or "300")
        if interval < 30:
            logger.warning("Polling interval %s is below 30s; using 30s", interval)
            interval = 30
        time.sleep(interval)


if __name__ == "__main__":
    main()
