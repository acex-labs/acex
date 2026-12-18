"""Poll Kubernetes and replace the assigned cluster snapshot in ACEX."""

import logging
import os
import sys
import time

from acex_client.auth import ClientCredentialsAuth
from acex_client.http import RestClient

from acex_k8s_agent.collector import KubernetesCollector

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("acex_k8s_agent")


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} must be set")
    return value


def main() -> None:
    try:
        api_url = _required("ACEX_API_URL").rstrip("/")
        agent_id = int(_required("ACEX_AGENT_ID"))
        client_id = _required("ACEX_CLIENT_ID")
        client_secret = _required("ACEX_CLIENT_SECRET")
        issuer_url = _required("ACEX_ISSUER_URL")
        cluster_id = int(_required("ACEX_K8S_CLUSTER_ID"))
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
