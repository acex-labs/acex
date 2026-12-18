---
kind: added
title: Fetch the assigned kubeconfig with an agent token
---
With `ACEX_K8S_AGENT_TOKEN` set, the Kubernetes agent fetches its cluster's kubeconfig from ACEX on each poll and
submits inventory with the same token, without OIDC client credentials or a mounted kubeconfig.
