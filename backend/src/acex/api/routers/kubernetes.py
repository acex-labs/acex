"""Kubernetes inventory and tracked component versions."""

import hmac
import secrets
from typing import Annotated

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.kubernetes.cluster_manager import KubernetesClusterManager
from acex_devkit.models.credential import CredentialCreate
from acex_devkit.models.kubernetes import (
    KubernetesAgentCreate,
    KubernetesAgentManifest,
    KubernetesAgentResponse,
    KubernetesAgentUpdate,
    KubernetesClusterCreate,
    KubernetesClusterResponse,
    KubernetesClusterUpdate,
    KubernetesComponentCreate,
    KubernetesComponentPolicyCreate,
    KubernetesComponentPolicyResponse,
    KubernetesComponentPolicyUpdate,
    KubernetesComponentResponse,
    KubernetesComponentSuggestion,
    KubernetesComponentUpdate,
    KubernetesNodeResponse,
    KubernetesSnapshot,
    KubernetesVersionCheckAccepted,
    KubernetesVersionCheckRequest,
    KubernetesVersionResponse,
    KubernetesVersionStatus,
    KubernetesWorkloadResponse,
)
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError

_READ = Depends(_auth.require_permission("kubernetes.read"))
_WRITE = Depends(_auth.require_permission("kubernetes.write"))
_INGEST = Depends(_auth.require_permission("kubernetes.ingest"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/kubernetes", tags=["Kubernetes"])
    clusters: KubernetesClusterManager = automation_engine.kubernetes
    agents = automation_engine.kubernetes_agents

    credentials = automation_engine.credential_manager

    def agent_manifest_scope(agent_id: int, authorization: Annotated[str, Header()] = "") -> KubernetesAgentManifest:
        prefix, _, presented = authorization.partition(" ")
        credential_id = agents.token_credential_id(agent_id)
        expected = credentials.get_secret(credential_id).fields.get("token") if credential_id else None
        if prefix.lower() != "bearer" or not presented or not expected or not hmac.compare_digest(
            presented.encode(), expected.encode()
        ):
            raise HTTPException(status_code=401, detail="Invalid Kubernetes agent token")

        return agents.manifest(agent_id)

    def agent_scope(
        agent_id: int,
        cluster_id: int,
        manifest: Annotated[KubernetesAgentManifest, Depends(agent_manifest_scope)],
    ) -> KubernetesAgentManifest:
        if cluster_id not in manifest.cluster_ids:
            raise HTTPException(status_code=403, detail=f"Cluster {cluster_id} is not assigned to this agent")
        return manifest

    @router.get(
        "/agents/{agent_id}/clusters",
        response_model=KubernetesAgentManifest,
    )
    def agent_clusters(manifest: Annotated[KubernetesAgentManifest, Depends(agent_manifest_scope)]):
        """Return the assigned cluster IDs for the agent holding its token."""
        return manifest

    @router.post("/agents/{agent_id}/token", status_code=status.HTTP_201_CREATED, dependencies=[_WRITE])
    def generate_agent_token(agent_id: int, response: Response):
        """Generate a random token, store it as an API token credential, and assign it to the agent."""
        agent = agents.get(agent_id)
        token = secrets.token_urlsafe(32)
        names = {row.name for row in credentials.query()}
        name = base = f"kubernetes-agent-{agent.name}-token"
        suffix = 2
        while name in names:
            name, suffix = f"{base}-{suffix}", suffix + 1
        credential = credentials.create(CredentialCreate(name=name, credential_type="token", fields={"token": token}))
        agents.update(agent_id, KubernetesAgentUpdate(token_credential_id=credential.id))
        response.headers["Cache-Control"] = "no-store"
        return {"token": token, "credential_id": credential.id, "credential_name": credential.name}

    @router.get("/agents/{agent_id}/clusters/{cluster_id}/kubeconfig")
    def agent_kubeconfig(
        cluster_id: int, response: Response, manifest: Annotated[KubernetesAgentManifest, Depends(agent_scope)]
    ):
        """The kubeconfig assigned to the cluster, for the agent that holds the agent token."""
        credential_id = clusters.get_cluster(cluster_id).credential_id
        if credential_id is None:
            raise HTTPException(status_code=404, detail=f"No kubeconfig is assigned to cluster {cluster_id}")
        response.headers["Cache-Control"] = "no-store"
        return {
            "kubeconfig": credentials.get_kubeconfig(credential_id),
            "interval_seconds": manifest.interval_seconds,
        }

    @router.put(
        "/agents/{agent_id}/clusters/{cluster_id}/snapshot",
        response_model=KubernetesClusterResponse,
        dependencies=[Depends(agent_scope)],
    )
    def agent_snapshot(cluster_id: int, payload: KubernetesSnapshot):
        return clusters.replace_snapshot(cluster_id, payload)

    @router.get("/clusters", response_model=list[KubernetesClusterResponse], dependencies=[_READ])
    def list_clusters():
        return clusters.list_clusters()

    @router.post(
        "/clusters",
        response_model=KubernetesClusterResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    def create_cluster(payload: KubernetesClusterCreate):
        try:
            return clusters.create_cluster(payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes cluster with that name already exists") from exc

    @router.get("/clusters/{cluster_id}", response_model=KubernetesClusterResponse, dependencies=[_READ])
    def get_cluster(cluster_id: int):
        return clusters.get_cluster(cluster_id)

    @router.patch("/clusters/{cluster_id}", response_model=KubernetesClusterResponse, dependencies=[_WRITE])
    def update_cluster(cluster_id: int, payload: KubernetesClusterUpdate):
        try:
            return clusters.update_cluster(cluster_id, payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes cluster with that name already exists") from exc

    @router.delete("/clusters/{cluster_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE])
    def delete_cluster(cluster_id: int):
        clusters.delete_cluster(cluster_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get("/clusters/{cluster_id}/nodes", response_model=list[KubernetesNodeResponse], dependencies=[_READ])
    def list_nodes(cluster_id: int):
        return clusters.list_nodes(cluster_id)

    @router.get(
        "/clusters/{cluster_id}/workloads",
        response_model=list[KubernetesWorkloadResponse],
        dependencies=[_READ],
    )
    def list_workloads(
        cluster_id: int,
        namespace: str | None = None,
        kind: str | None = None,
        tracked: bool | None = None,
        q: str | None = Query(default=None, max_length=200),
    ):
        return clusters.list_workloads(cluster_id, namespace=namespace, kind=kind, query=q, tracked=tracked)

    @router.get("/workloads/{workload_id}", response_model=KubernetesWorkloadResponse, dependencies=[_READ])
    def get_workload(workload_id: int):
        return clusters.get_workload(workload_id)

    @router.put(
        "/clusters/{cluster_id}/snapshot",
        response_model=KubernetesClusterResponse,
        dependencies=[_INGEST],
    )
    def replace_snapshot(cluster_id: int, payload: KubernetesSnapshot):
        return clusters.replace_snapshot(cluster_id, payload)

    @router.post(
        "/agents",
        response_model=KubernetesAgentResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    def create_agent(payload: KubernetesAgentCreate):
        try:
            return agents.create(payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes agent with that name already exists") from exc

    @router.get("/agents", response_model=list[KubernetesAgentResponse], dependencies=[_READ])
    def list_agents():
        return agents.query()

    @router.get("/agents/{agent_id}", response_model=KubernetesAgentResponse, dependencies=[_READ])
    def get_agent(agent_id: int):
        return agents.get(agent_id)

    @router.patch("/agents/{agent_id}", response_model=KubernetesAgentResponse, dependencies=[_WRITE])
    def update_agent(agent_id: int, payload: KubernetesAgentUpdate):
        try:
            return agents.update(agent_id, payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes agent with that name already exists") from exc

    @router.delete("/agents/{agent_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE])
    def delete_agent(agent_id: int):
        agents.delete(agent_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get("/agents/{agent_id}/manifest", dependencies=[_INGEST])
    def agent_manifest(agent_id: int):
        return agents.manifest(agent_id)

    components = automation_engine.kubernetes_components
    version_checker = automation_engine.kubernetes_version_checker

    @router.get("/components/suggestions", response_model=list[KubernetesComponentSuggestion], dependencies=[_READ])
    def component_suggestions():
        return components.suggestions()

    @router.get("/components", response_model=list[KubernetesComponentResponse], dependencies=[_READ])
    def list_components():
        return components.query()

    @router.post(
        "/components",
        response_model=KubernetesComponentResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    def create_component(payload: KubernetesComponentCreate):
        try:
            return components.create(payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes component with that name already exists") from exc

    @router.get("/components/{component_id}", response_model=KubernetesComponentResponse, dependencies=[_READ])
    def get_component(component_id: int):
        return components.get(component_id)

    @router.patch("/components/{component_id}", response_model=KubernetesComponentResponse, dependencies=[_WRITE])
    def update_component(component_id: int, payload: KubernetesComponentUpdate):
        try:
            return components.update(component_id, payload)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="A Kubernetes component with that name already exists") from exc

    @router.delete("/components/{component_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE])
    def delete_component(component_id: int):
        components.delete(component_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get(
        "/components/{component_id}/policies",
        response_model=list[KubernetesComponentPolicyResponse],
        dependencies=[_READ],
    )
    def list_policies(component_id: int):
        return components.policies(component_id)

    @router.post(
        "/components/{component_id}/policies",
        response_model=KubernetesComponentPolicyResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    def create_policy(
        component_id: int,
        payload: KubernetesComponentPolicyCreate,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        return components.create_policy(component_id, payload, updated_by=_auth.actor_of(user))

    @router.patch(
        "/components/{component_id}/policies/{policy_id}",
        response_model=KubernetesComponentPolicyResponse,
        dependencies=[_WRITE],
    )
    def update_policy(
        component_id: int,
        policy_id: int,
        payload: KubernetesComponentPolicyUpdate,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        return components.update_policy(component_id, policy_id, payload, updated_by=_auth.actor_of(user))

    @router.delete(
        "/components/{component_id}/policies/{policy_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        dependencies=[_WRITE],
    )
    def delete_policy(component_id: int, policy_id: int):
        components.delete_policy(component_id, policy_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get("/versions", response_model=list[KubernetesVersionResponse], dependencies=[_READ])
    def versions(
        cluster_id: int | None = None,
        version_status: KubernetesVersionStatus | None = Query(default=None, alias="status"),  # noqa: B008
    ):
        return version_checker.versions(cluster_id=cluster_id, status=version_status)

    @router.post(
        "/versions/check",
        response_model=KubernetesVersionCheckAccepted,
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[_WRITE],
    )
    def check_versions(
        background_tasks: BackgroundTasks,
        payload: KubernetesVersionCheckRequest | None = None,
    ):
        background_tasks.add_task(version_checker.check, payload.component_ids if payload else None)
        return KubernetesVersionCheckAccepted(accepted=True)

    return router
