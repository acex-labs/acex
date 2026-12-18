# ACE-X Kubernetes agent

The agent periodically reads Kubernetes nodes, Deployments, StatefulSets, DaemonSets, CronJobs, and the API server
version, then replaces the assigned cluster snapshot in ACEX. It never reads Secrets or container environment values,
arguments, logs, or annotations.

## Run outside a cluster

Install the package with Poetry and provide a kubeconfig:

```sh
ACEX_API_URL=https://acex.example.com \
ACEX_AGENT_ID=1 \
ACEX_K8S_CLUSTER_ID=1 \
ACEX_CLIENT_ID=acex-k8s-agent \
ACEX_CLIENT_SECRET=... \
ACEX_ISSUER_URL=https://identity.example.com/realms/acex \
ACEX_K8S_MODE=kubeconfig \
KUBECONFIG="$HOME/.kube/config" \
poetry run acex-k8s-agent
```

For in-cluster use, omit `ACEX_K8S_MODE` and `KUBECONFIG`; the Kubernetes Python client loads the ServiceAccount
credentials. Set `ACEX_K8S_INTERVAL` to override the ACEX manifest interval (minimum 30 seconds; default 300 seconds).
The OIDC client credentials must hold `kubernetes.ingest`.

Create a Kubernetes agent in ACEX and assign it to the cluster before starting the process. Build-time Kubernetes
API access is read-only and scoped to the resources below.

## Use a kubeconfig stored in ACEX

Assign a kubeconfig credential to the cluster in the ACEX Kubernetes page. In Settings → Kubernetes Agents, give the
agent an API Token credential (select an existing one or generate one), assign all intended clusters to that agent,
then run one agent process with only the token:

```sh
ACEX_API_URL=https://acex.example.com \
ACEX_AGENT_ID=1 \
ACEX_K8S_AGENT_TOKEN=... \
poetry run acex-k8s-agent
```

The agent fetches its assigned cluster IDs and each kubeconfig from ACEX on every poll, then submits a snapshot for
each cluster. Kubeconfigs are kept in memory only. Changing cluster assignments takes effect on the next poll.

## RBAC

Apply [deploy/rbac.yaml](deploy/rbac.yaml) in the target cluster. The agent needs only list/get/watch access for
inventory and `/version`; it does not need access to Secrets, ConfigMaps, pod logs, exec, or write operations.

## Container image

The package Dockerfile is intended to be built from the repository root so its local client and devkit dependencies
resolve from the same source tree.
