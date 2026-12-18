"""Store and query Kubernetes snapshots and agent configuration."""

from datetime import UTC, datetime

from acex.kubernetes.component_manager import KubernetesComponentManager
from acex.models.credential import Credential
from acex.models.kubernetes import (
    KubernetesAgent,
    KubernetesAgentClusterLink,
    KubernetesCluster,
    KubernetesComponentPolicy,
    KubernetesContainer,
    KubernetesNode,
    KubernetesWorkload,
)
from acex_devkit.models.kubernetes import (
    KubernetesAgentCreate,
    KubernetesAgentManifest,
    KubernetesAgentResponse,
    KubernetesAgentUpdate,
    KubernetesClusterCreate,
    KubernetesClusterResponse,
    KubernetesClusterUpdate,
    KubernetesContainerResponse,
    KubernetesNodeResponse,
    KubernetesSnapshot,
    KubernetesWorkloadResponse,
)
from fastapi import HTTPException
from sqlalchemy import delete, func
from sqlmodel import select


def parse_image_reference(image: str) -> tuple[str, str | None, str | None]:
    """Split an OCI image reference without mistaking a registry port for its tag."""
    reference, separator, digest = image.partition("@")
    digest_value = digest if separator else None
    slash = reference.rfind("/")
    colon = reference.rfind(":")
    if colon > slash:
        repository, tag = reference[:colon], reference[colon + 1 :]
    else:
        repository, tag = reference, None
    if not repository:
        raise ValueError(f"Invalid container image reference: {image!r}")
    return repository, tag, digest_value


class KubernetesClusterManager:
    def __init__(self, db_manager, component_manager: KubernetesComponentManager | None = None):
        self.db = db_manager
        self.components = component_manager or KubernetesComponentManager(db_manager)

    def list_clusters(self) -> list[KubernetesClusterResponse]:
        session = next(self.db.get_session())
        try:
            clusters = session.exec(select(KubernetesCluster).order_by(KubernetesCluster.name)).all()
            return [self._cluster_response(session, row) for row in clusters]
        finally:
            session.close()

    def create_cluster(self, payload: KubernetesClusterCreate) -> KubernetesClusterResponse:
        session = next(self.db.get_session())
        try:
            self._check_agent(session, payload.agent_id)
            self._check_credential(session, payload.credential_id)
            row = KubernetesCluster(**payload.model_dump())
            session.add(row)
            session.flush()
            if row.agent_id is not None:
                session.add(KubernetesAgentClusterLink(agent_id=row.agent_id, cluster_id=row.id))
            session.commit()
            session.refresh(row)
            return self._cluster_response(session, row)
        finally:
            session.close()

    def get_cluster(self, cluster_id: int) -> KubernetesClusterResponse:
        session = next(self.db.get_session())
        try:
            return self._cluster_response(session, self._cluster(session, cluster_id))
        finally:
            session.close()

    def update_cluster(self, cluster_id: int, payload: KubernetesClusterUpdate) -> KubernetesClusterResponse:
        session = next(self.db.get_session())
        try:
            row = self._cluster(session, cluster_id)
            if "name" in payload.model_fields_set and not payload.name:
                raise HTTPException(status_code=422, detail="Cluster name cannot be empty")
            if "agent_id" in payload.model_fields_set:
                self._check_agent(session, payload.agent_id)
                _set_cluster_agent(session, cluster_id, payload.agent_id)
            if "credential_id" in payload.model_fields_set:
                self._check_credential(session, payload.credential_id)
            for name in payload.model_fields_set:
                setattr(row, name, getattr(payload, name))
            session.add(row)
            session.commit()
            session.refresh(row)
            return self._cluster_response(session, row)
        finally:
            session.close()

    def delete_cluster(self, cluster_id: int) -> None:
        session = next(self.db.get_session())
        try:
            self._cluster(session, cluster_id)
            workload_ids = session.exec(
                select(KubernetesWorkload.id).where(KubernetesWorkload.cluster_id == cluster_id)
            ).all()
            if workload_ids:
                session.exec(delete(KubernetesContainer).where(KubernetesContainer.workload_id.in_(workload_ids)))
            session.exec(delete(KubernetesWorkload).where(KubernetesWorkload.cluster_id == cluster_id))
            session.exec(delete(KubernetesNode).where(KubernetesNode.cluster_id == cluster_id))
            session.exec(delete(KubernetesComponentPolicy).where(KubernetesComponentPolicy.cluster_id == cluster_id))
            session.exec(delete(KubernetesAgentClusterLink).where(KubernetesAgentClusterLink.cluster_id == cluster_id))
            session.delete(session.get(KubernetesCluster, cluster_id))
            session.commit()
        finally:
            session.close()

    def list_nodes(self, cluster_id: int) -> list[KubernetesNodeResponse]:
        session = next(self.db.get_session())
        try:
            self._cluster(session, cluster_id)
            rows = session.exec(
                select(KubernetesNode).where(KubernetesNode.cluster_id == cluster_id).order_by(KubernetesNode.name)
            ).all()
            return [KubernetesNodeResponse.model_validate(row) for row in rows]
        finally:
            session.close()

    def list_workloads(
        self,
        cluster_id: int,
        *,
        namespace: str | None = None,
        kind: str | None = None,
        query: str | None = None,
        tracked: bool | None = None,
    ) -> list[KubernetesWorkloadResponse]:
        session = next(self.db.get_session())
        try:
            self._cluster(session, cluster_id)
            statement = select(KubernetesWorkload).where(KubernetesWorkload.cluster_id == cluster_id)
            if namespace is not None:
                statement = statement.where(KubernetesWorkload.namespace == namespace)
            if kind is not None:
                statement = statement.where(KubernetesWorkload.kind == kind)
            if query:
                statement = statement.where(KubernetesWorkload.name.ilike(f"%{query}%"))
            rows = session.exec(statement.order_by(KubernetesWorkload.namespace, KubernetesWorkload.name)).all()
            result = []
            for row in rows:
                component = self.components.matching_component(session, row)
                if tracked is None or (component is not None) == tracked:
                    result.append(self._workload_response(session, row, component))
            return result
        finally:
            session.close()

    def get_workload(self, workload_id: int) -> KubernetesWorkloadResponse:
        session = next(self.db.get_session())
        try:
            row = session.get(KubernetesWorkload, workload_id)
            if row is None:
                raise HTTPException(status_code=404, detail=f"No Kubernetes workload {workload_id}")
            return self._workload_response(session, row, self.components.matching_component(session, row))
        finally:
            session.close()

    def replace_snapshot(self, cluster_id: int, snapshot: KubernetesSnapshot) -> KubernetesClusterResponse:
        """Replace a cluster's inventory in one transaction, including empty snapshots."""
        session = next(self.db.get_session())
        try:
            cluster = self._cluster(session, cluster_id)
            old_workloads = session.exec(
                select(KubernetesWorkload.id).where(KubernetesWorkload.cluster_id == cluster_id)
            ).all()
            if old_workloads:
                session.exec(delete(KubernetesContainer).where(KubernetesContainer.workload_id.in_(old_workloads)))
            session.exec(delete(KubernetesWorkload).where(KubernetesWorkload.cluster_id == cluster_id))
            session.exec(delete(KubernetesNode).where(KubernetesNode.cluster_id == cluster_id))

            session.add_all(KubernetesNode(cluster_id=cluster_id, **item.model_dump()) for item in snapshot.nodes)
            for item in snapshot.workloads:
                workload = KubernetesWorkload(
                    cluster_id=cluster_id,
                    namespace=item.namespace,
                    kind=item.kind,
                    name=item.name,
                    replicas_desired=item.replicas_desired,
                    replicas_ready=item.replicas_ready,
                    labels=item.labels,
                    helm_chart=item.helm_chart,
                    helm_release=item.helm_release,
                )
                session.add(workload)
                session.flush()
                for container in item.containers:
                    try:
                        repository, tag, digest = parse_image_reference(container.image)
                    except ValueError as exc:
                        raise HTTPException(status_code=422, detail=str(exc)) from exc
                    session.add(
                        KubernetesContainer(
                            workload_id=workload.id,
                            name=container.name,
                            image=container.image,
                            image_repository=repository,
                            image_tag=tag,
                            image_digest=digest,
                        )
                    )

            cluster.kubernetes_version = snapshot.kubernetes_version
            cluster.last_snapshot_at = datetime.now(UTC)
            session.add(cluster)
            session.commit()
            session.refresh(cluster)
            return self._cluster_response(session, cluster)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @staticmethod
    def _cluster(session, cluster_id: int) -> KubernetesCluster:
        row = session.get(KubernetesCluster, cluster_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"No Kubernetes cluster {cluster_id}")
        return row

    @staticmethod
    def _check_agent(session, agent_id: int | None) -> None:
        if agent_id is not None and session.get(KubernetesAgent, agent_id) is None:
            raise HTTPException(status_code=404, detail=f"No Kubernetes agent {agent_id}")

    @staticmethod
    def _check_credential(session, credential_id: int | None) -> None:
        if credential_id is not None:
            credential = session.get(Credential, credential_id)
            if credential is None or credential.credential_type != "kubeconfig":
                raise HTTPException(status_code=422, detail="Select an existing Kubernetes kubeconfig credential")

    @staticmethod
    def _cluster_response(session, row: KubernetesCluster) -> KubernetesClusterResponse:
        node_count = session.exec(
            select(func.count()).select_from(KubernetesNode).where(KubernetesNode.cluster_id == row.id)
        ).one()
        workload_count = session.exec(
            select(func.count()).select_from(KubernetesWorkload).where(KubernetesWorkload.cluster_id == row.id)
        ).one()
        return KubernetesClusterResponse(
            **row.model_dump(),
            created_at=row.created_at,
            updated_at=row.updated_at,
            node_count=node_count,
            workload_count=workload_count,
        )

    @staticmethod
    def _workload_response(session, row: KubernetesWorkload, component=None) -> KubernetesWorkloadResponse:
        containers = session.exec(
            select(KubernetesContainer)
            .where(KubernetesContainer.workload_id == row.id)
            .order_by(KubernetesContainer.id)
        ).all()
        return KubernetesWorkloadResponse(
            **row.model_dump(),
            containers=[KubernetesContainerResponse.model_validate(container) for container in containers],
            component_id=component.id if component else None,
            component_name=component.name if component else None,
        )


class KubernetesAgentManager:
    def __init__(self, db_manager):
        self.db = db_manager

    def create(self, payload: KubernetesAgentCreate) -> KubernetesAgentResponse:
        session = next(self.db.get_session())
        try:
            self._check_clusters(session, payload.cluster_ids)
            _check_token_credential(session, payload.token_credential_id)
            agent = KubernetesAgent(
                name=payload.name,
                description=payload.description,
                interval_seconds=payload.interval_seconds,
                enabled=payload.enabled,
                token_credential_id=payload.token_credential_id,
            )
            session.add(agent)
            session.flush()
            self._set_clusters(session, agent.id, payload.cluster_ids)
            session.commit()
            session.refresh(agent)
            return self._response(session, agent)
        finally:
            session.close()

    def query(self) -> list[KubernetesAgentResponse]:
        session = next(self.db.get_session())
        try:
            return [
                self._response(session, agent)
                for agent in session.exec(select(KubernetesAgent).order_by(KubernetesAgent.name)).all()
            ]
        finally:
            session.close()

    def get(self, agent_id: int) -> KubernetesAgentResponse:
        session = next(self.db.get_session())
        try:
            return self._response(session, self._agent(session, agent_id))
        finally:
            session.close()

    def update(self, agent_id: int, payload: KubernetesAgentUpdate) -> KubernetesAgentResponse:
        session = next(self.db.get_session())
        try:
            agent = self._agent(session, agent_id)
            if payload.cluster_ids is not None:
                self._check_clusters(session, payload.cluster_ids)
                self._set_clusters(session, agent_id, payload.cluster_ids)
            if "token_credential_id" in payload.model_fields_set:
                _check_token_credential(session, payload.token_credential_id)
            for name in ("name", "description", "interval_seconds", "enabled", "token_credential_id"):
                if name in payload.model_fields_set:
                    value = getattr(payload, name)
                    if name == "name" and not value:
                        raise HTTPException(status_code=422, detail="Agent name cannot be empty")
                    setattr(agent, name, value)
            agent.config_revision += 1
            session.add(agent)
            session.commit()
            session.refresh(agent)
            return self._response(session, agent)
        finally:
            session.close()

    def delete(self, agent_id: int) -> None:
        session = next(self.db.get_session())
        try:
            agent = self._agent(session, agent_id)
            clusters = session.exec(
                select(KubernetesAgentClusterLink.cluster_id).where(KubernetesAgentClusterLink.agent_id == agent_id)
            ).all()
            for cluster_id in clusters:
                cluster = session.get(KubernetesCluster, cluster_id)
                if cluster is not None and cluster.agent_id == agent_id:
                    cluster.agent_id = None
                    session.add(cluster)
            session.exec(delete(KubernetesAgentClusterLink).where(KubernetesAgentClusterLink.agent_id == agent_id))
            session.delete(agent)
            session.commit()
        finally:
            session.close()

    def manifest(self, agent_id: int) -> KubernetesAgentManifest:
        session = next(self.db.get_session())
        try:
            agent = self._agent(session, agent_id)
            if not agent.enabled:
                raise HTTPException(status_code=404, detail=f"Kubernetes agent {agent_id} is disabled")
            clusters = session.exec(
                select(KubernetesAgentClusterLink.cluster_id)
                .where(KubernetesAgentClusterLink.agent_id == agent_id)
                .order_by(KubernetesAgentClusterLink.cluster_id)
            ).all()
            session.commit()
            return KubernetesAgentManifest(
                agent_id=agent_id,
                config_revision=agent.config_revision,
                interval_seconds=agent.interval_seconds,
                cluster_ids=list(clusters),
            )
        finally:
            session.close()

    def token_credential_id(self, agent_id: int) -> int | None:
        session = next(self.db.get_session())
        try:
            agent = session.get(KubernetesAgent, agent_id)
            return agent.token_credential_id if agent else None
        finally:
            session.close()

    @staticmethod
    def _agent(session, agent_id: int) -> KubernetesAgent:
        row = session.get(KubernetesAgent, agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"No Kubernetes agent {agent_id}")
        return row

    @staticmethod
    def _check_clusters(session, cluster_ids: list[int]) -> None:
        found = (
            set(session.exec(select(KubernetesCluster.id).where(KubernetesCluster.id.in_(set(cluster_ids)))).all())
            if cluster_ids
            else set()
        )
        missing = sorted(set(cluster_ids) - found)
        if missing:
            raise HTTPException(status_code=404, detail=f"No Kubernetes clusters: {missing}")

    @staticmethod
    def _set_clusters(session, agent_id: int, cluster_ids: list[int]) -> None:
        previous = set(
            session.exec(
                select(KubernetesAgentClusterLink.cluster_id).where(KubernetesAgentClusterLink.agent_id == agent_id)
            ).all()
        )
        desired = set(cluster_ids)
        for cluster_id in previous - desired:
            cluster = session.get(KubernetesCluster, cluster_id)
            if cluster is not None and cluster.agent_id == agent_id:
                cluster.agent_id = None
                session.add(cluster)
        for cluster_id in desired:
            cluster = session.get(KubernetesCluster, cluster_id)
            if cluster.agent_id is not None and cluster.agent_id != agent_id:
                raise HTTPException(
                    status_code=409,
                    detail=f"Kubernetes cluster {cluster_id} is already assigned to agent {cluster.agent_id}",
                )
            cluster.agent_id = agent_id
            session.add(cluster)
        session.exec(delete(KubernetesAgentClusterLink).where(KubernetesAgentClusterLink.agent_id == agent_id))
        session.add_all(
            KubernetesAgentClusterLink(agent_id=agent_id, cluster_id=cluster_id)
            for cluster_id in dict.fromkeys(cluster_ids)
        )

    @staticmethod
    def _response(session, agent: KubernetesAgent) -> KubernetesAgentResponse:
        cluster_ids = session.exec(
            select(KubernetesAgentClusterLink.cluster_id)
            .where(KubernetesAgentClusterLink.agent_id == agent.id)
            .order_by(KubernetesAgentClusterLink.cluster_id)
        ).all()
        return KubernetesAgentResponse(
            id=agent.id,
            name=agent.name,
            description=agent.description,
            interval_seconds=agent.interval_seconds,
            enabled=agent.enabled,
            cluster_ids=list(cluster_ids),
            config_revision=agent.config_revision,
            acked_revision=agent.acked_revision,
            token_credential_id=agent.token_credential_id,
        )


def _check_token_credential(session, credential_id: int | None) -> None:
    if credential_id is not None:
        credential = session.get(Credential, credential_id)
        if credential is None or credential.credential_type != "token":
            raise HTTPException(status_code=422, detail="Select an existing API token credential")


def _set_cluster_agent(session, cluster_id: int, agent_id: int | None) -> None:
    cluster = session.get(KubernetesCluster, cluster_id)
    if cluster is None:
        return
    if agent_id is not None:
        links = session.exec(
            select(KubernetesAgentClusterLink.agent_id).where(KubernetesAgentClusterLink.cluster_id == cluster_id)
        ).all()
        current = next((linked for linked in links if linked != agent_id), None)
        if current is not None:
            raise HTTPException(
                status_code=409, detail=f"Kubernetes cluster {cluster_id} is already assigned to agent {current}"
            )
    session.exec(delete(KubernetesAgentClusterLink).where(KubernetesAgentClusterLink.cluster_id == cluster_id))
    cluster.agent_id = agent_id
    session.add(cluster)
    if agent_id is not None:
        session.add(KubernetesAgentClusterLink(agent_id=agent_id, cluster_id=cluster_id))
