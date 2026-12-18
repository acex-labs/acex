# Kubernetes inventory and version tracking

ACEX can collect Kubernetes cluster inventory and compare tracked component versions with an external release
source or a pinned golden version. Collection is read-only: the agent sends node properties, workload metadata,
container names and image references. It does not read Secrets, container environment values, arguments, logs, or
annotations.

## Set up the agent

Create a cluster and an agent with the Kubernetes API. The agent's `cluster_ids` assignment is also used to
authorize which snapshots it may send:

```bash
curl -X POST "$API/api/v1/kubernetes/clusters" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"production"}'

curl -X POST "$API/api/v1/kubernetes/agents" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"production-k8s-agent","cluster_ids":[1]}'
```

Use the IDs returned by your API rather than assuming they are `1`. Give the agent's OIDC service account the
`kubernetes.ingest` permission. Users who create clusters and agents need `kubernetes.write`; readers need
`kubernetes.read`.

Apply the read-only ServiceAccount, ClusterRole, and binding from
`agents/k8s-agent/deploy/rbac.yaml` in the target cluster. Build the image with
`agents/k8s-agent/Dockerfile` from the repository root. Configure the container with
`ACEX_API_URL`, `ACEX_AGENT_ID`, `ACEX_K8S_CLUSTER_ID`, `ACEX_CLIENT_ID`, `ACEX_CLIENT_SECRET`, and
`ACEX_ISSUER_URL`. For an in-cluster deployment, leave `ACEX_K8S_MODE` and `KUBECONFIG` unset so the Kubernetes
client uses the ServiceAccount. Set `ACEX_K8S_INTERVAL` to change the polling interval (minimum 30 seconds; default
300 seconds).

For local collection, set `ACEX_K8S_MODE=kubeconfig` and `KUBECONFIG` to a kubeconfig file. The agent also needs
`kubernetes.ingest` and must be assigned to the cluster in ACEX.

Inventory is available under `/api/v1/kubernetes`: clusters, nodes, workloads, and their container image references.
The agent replaces a cluster's previous snapshot on each successful poll. Workload queries accept `namespace`,
`kind`, `tracked`, and `q` filters.

## Track a workload

List workloads and choose one to track:

```bash
curl "$API/api/v1/kubernetes/clusters/1/workloads" \
  -H "Authorization: Bearer $TOKEN"
```

Create a component with `from_workload_id` to prefill a selector from that workload. A component name matching a
built-in suggestion also fills in its default version source and selector when those fields are omitted:

```bash
curl -X POST "$API/api/v1/kubernetes/components" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"envoy-gateway","from_workload_id":42}'
```

The selector can match `namespace`, `kind`, `name`, `container`, `image_repository`, `helm_chart`, and
`helm_release`. `name` and `image_repository` support `*` globs. If multiple components match a workload, the
component with the lowest ID wins. `version_from` can be `image_tag`, `helm_chart`, `cluster_version`, or
`label:<key>`.

Review available defaults at `GET /api/v1/kubernetes/components/suggestions`. To configure a custom component,
provide a `match` selector and one of `github_releases`, `endoflife`, `helm_index`, or `none` as `source_type`.
Version checks run every six hours and can also be requested with
`POST /api/v1/kubernetes/versions/check`.

## Pin a golden version

Create a policy for a component. A policy without `cluster_id` applies to every cluster; a cluster-specific golden
policy takes precedence over the global golden policy, which takes precedence over the latest version from the
configured source:

```bash
curl -X POST "$API/api/v1/kubernetes/components/2/policies" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"version":"1.2.3","golden":true}'
```

Only one golden version is allowed per component and cluster scope. Read comparisons at
`GET /api/v1/kubernetes/versions`; each component/cluster row includes the running versions, target, status, and
any source-check error. Kubernetes API access requires `kubernetes.read` to view and `kubernetes.write` to manage
components and policies.
