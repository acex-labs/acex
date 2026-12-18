---
kind: added
title: Store kubeconfig credentials and issue Kubernetes agent tokens
---
Kubeconfigs can be stored as credentials and assigned to Kubernetes clusters. Each
Kubernetes agent authenticates with an API Token credential set in `token_credential_id`; `POST
/kubernetes/agents/{id}/token` generates one and saves it as a credential. The agent uses the token to fetch its
assigned cluster's kubeconfig and submit snapshots.
