from datetime import UTC, datetime

from acex.models.asset import Asset, AssetCluster
from acex.models.authorship import audit_of, touch
from acex.models.collection_agent import (
    CollectionAgent,
    CollectionAgentMatchRule,
    CollectionAgentMatchRuleCreate,
    CollectionAgentNodeLink,
)
from acex.models.credential import Credential, NodeCredential
from acex.models.logical_node import LogicalNode
from acex.models.management_connections import ManagementConnection
from acex.models.node import Node
from acex.models.regions import SiteRegionAssignment
from acex.utils.agent_node_links import set_agent_nodes
from acex.utils.agent_times import now_text, with_zone
from acex.utils.collection_state import record, summary_for
from acex_devkit.models.agent_manifest import AckResult, AgentNodeSet, AgentNodeSetResult
from acex_devkit.models.collection_agent import (
    CollectionAgentAck,
    CollectionAgentCreate,
    CollectionAgentMatchRuleResponse,
    CollectionAgentResponse,
    CollectionAgentUpdate,
)
from acex_devkit.models.collection_state import (
    AgentCollectionSummary,
    CollectionResultsAccepted,
    CollectionResultsUpload,
)
from acex_devkit.models.node_response import AssetRefType
from fastapi import HTTPException
from sqlalchemy import delete
from sqlmodel import select


class CollectionAgentManager:
    def __init__(self, db_manager):
        self.db = db_manager

    def _bump_revision(self, session, agent_id: int):
        agent = session.get(CollectionAgent, agent_id)
        if agent:
            agent.config_revision = (agent.config_revision or 0) + 1

    def _resolve_rule_nodes(self, session, rules: list[CollectionAgentMatchRule]) -> set[int]:
        if not rules:
            return set()

        matched_ids = set()
        for rule in rules:
            statement = select(Node.id)

            needs_ln = any([rule.site, rule.role, rule.region])
            if needs_ln:
                statement = statement.join(LogicalNode, Node.logical_node_id == LogicalNode.id)
                if rule.site:
                    statement = statement.where(LogicalNode.site.ilike(f"{rule.site}%"))
                if rule.role:
                    statement = statement.where(LogicalNode.role.ilike(f"{rule.role}%"))
                if rule.region:
                    site_names = list(
                        session.exec(
                            select(SiteRegionAssignment.site_name).where(
                                SiteRegionAssignment.region_name == rule.region
                            )
                        ).all()
                    )
                    if site_names:
                        statement = statement.where(LogicalNode.site.in_(site_names))
                    else:
                        continue

            needs_asset = any([rule.vendor, rule.os])
            if needs_asset:
                statement = statement.join(Asset, Node.asset_ref_id == Asset.id)
                if rule.vendor:
                    statement = statement.where(Asset.vendor.ilike(f"{rule.vendor}%"))
                if rule.os:
                    statement = statement.where(Asset.os.ilike(f"{rule.os}%"))

            if rule.admin_status:
                statement = statement.where(Node.admin_status == rule.admin_status)
            if rule.provision_status:
                statement = statement.where(Node.provision_status == rule.provision_status)

            matched_ids |= set(session.exec(statement).all())

        return matched_ids

    def _get_agent_response(self, session, agent: CollectionAgent) -> CollectionAgentResponse:
        node_links = session.exec(
            select(CollectionAgentNodeLink).where(CollectionAgentNodeLink.collection_agent_id == agent.id)
        ).all()
        rules = session.exec(
            select(CollectionAgentMatchRule).where(CollectionAgentMatchRule.collection_agent_id == agent.id)
        ).all()

        explicit_node_ids = [link.node_id for link in node_links]
        rule_matched_ids = self._resolve_rule_nodes(session, rules)
        resolved = sorted(set(explicit_node_ids) | rule_matched_ids)

        return CollectionAgentResponse(
            id=agent.id,
            name=agent.name,
            description=agent.description,
            interval_seconds=agent.interval_seconds,
            enabled=agent.enabled,
            config_revision=agent.config_revision or 0,
            last_manifest_poll=with_zone(agent.last_manifest_poll),
            acked_revision=agent.acked_revision or 0,
            acked_at=with_zone(agent.acked_at),
            agent_version=agent.agent_version,
            build_id=agent.build_id,
            build_ref=agent.build_ref,
            **audit_of(agent),
            nodes=explicit_node_ids,
            rules=[
                CollectionAgentMatchRuleResponse(
                    id=r.id,
                    region=r.region,
                    site=r.site,
                    vendor=r.vendor,
                    os=r.os,
                    admin_status=r.admin_status,
                    provision_status=r.provision_status,
                    role=r.role,
                )
                for r in rules
            ],
            resolved_nodes=resolved,
        )

    # --- CRUD ---

    def create(self, payload: CollectionAgentCreate) -> CollectionAgentResponse:
        session = next(self.db.get_session())
        try:
            agent = CollectionAgent(
                name=payload.name,
                description=payload.description,
                interval_seconds=payload.interval_seconds,
                enabled=payload.enabled,
            )
            session.add(agent)
            session.commit()
            session.refresh(agent)
            return self._get_agent_response(session, agent)
        finally:
            session.close()

    def query(
        self,
        name: str | None = None,
        enabled: bool | None = None,
    ) -> list[CollectionAgentResponse]:
        session = next(self.db.get_session())
        try:
            statement = select(CollectionAgent)
            if name is not None:
                statement = statement.where(CollectionAgent.name.ilike(f"{name}%"))
            if enabled is not None:
                statement = statement.where(CollectionAgent.enabled == enabled)
            agents = session.exec(statement).all()
            return [self._get_agent_response(session, agent) for agent in agents]
        finally:
            session.close()

    def get(self, id: int) -> CollectionAgentResponse:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")
            return self._get_agent_response(session, agent)
        finally:
            session.close()

    def update(self, id: int, payload: CollectionAgentUpdate) -> CollectionAgentResponse:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")

            for field in ["name", "description", "interval_seconds", "enabled"]:
                value = getattr(payload, field)
                if value is not None:
                    setattr(agent, field, value)

            self._bump_revision(session, id)
            session.commit()
            session.refresh(agent)
            return self._get_agent_response(session, agent)
        finally:
            session.close()

    def delete(self, id: int) -> None:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")

            session.execute(delete(CollectionAgentNodeLink).where(CollectionAgentNodeLink.collection_agent_id == id))
            session.execute(delete(CollectionAgentMatchRule).where(CollectionAgentMatchRule.collection_agent_id == id))

            session.delete(agent)
            session.commit()
        finally:
            session.close()

    # --- Node mapping ---

    def add_node(self, id: int, node_id: int) -> None:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")

            node = session.get(Node, node_id)
            if not node:
                raise HTTPException(status_code=404, detail="Node not found")

            existing = session.exec(
                select(CollectionAgentNodeLink).where(
                    CollectionAgentNodeLink.collection_agent_id == id,
                    CollectionAgentNodeLink.node_id == node_id,
                )
            ).first()
            if existing:
                raise HTTPException(status_code=409, detail="Node already assigned to this collection agent")

            link = CollectionAgentNodeLink(collection_agent_id=id, node_id=node_id)
            session.add(link)
            self._bump_revision(session, id)
            touch(session, agent)
            session.commit()
        finally:
            session.close()

    def remove_node(self, id: int, node_id: int) -> None:
        session = next(self.db.get_session())
        try:
            link = session.exec(
                select(CollectionAgentNodeLink).where(
                    CollectionAgentNodeLink.collection_agent_id == id,
                    CollectionAgentNodeLink.node_id == node_id,
                )
            ).first()
            if not link:
                raise HTTPException(status_code=404, detail="Node not assigned to this collection agent")

            session.delete(link)
            self._bump_revision(session, id)
            touch(session, session.get(CollectionAgent, id))
            session.commit()
        finally:
            session.close()

    def set_nodes(self, id: int, payload: AgentNodeSet) -> AgentNodeSetResult:
        """Declaratively set the agent's explicit nodes (see `AgentNodeSet`)."""
        session = next(self.db.get_session())
        try:
            return set_agent_nodes(
                session,
                agent_model=CollectionAgent,
                link_model=CollectionAgentNodeLink,
                agent_fk="collection_agent_id",
                agent_id=id,
                node_ids=payload.node_ids,
                expected_revision=payload.expected_revision,
            )
        finally:
            session.close()

    # --- Match rules ---

    def add_rule(self, id: int, payload: CollectionAgentMatchRuleCreate) -> CollectionAgentMatchRuleResponse:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")

            rule = CollectionAgentMatchRule(
                collection_agent_id=id,
                region=payload.region,
                site=payload.site,
                vendor=payload.vendor,
                os=payload.os,
                admin_status=payload.admin_status,
                provision_status=payload.provision_status,
                role=payload.role,
            )
            session.add(rule)
            self._bump_revision(session, id)
            touch(session, agent)
            session.commit()
            session.refresh(rule)
            return CollectionAgentMatchRuleResponse(
                id=rule.id,
                region=rule.region,
                site=rule.site,
                vendor=rule.vendor,
                os=rule.os,
                admin_status=rule.admin_status,
                provision_status=rule.provision_status,
                role=rule.role,
            )
        finally:
            session.close()

    def remove_rule(self, id: int, rule_id: int) -> None:
        session = next(self.db.get_session())
        try:
            rule = session.exec(
                select(CollectionAgentMatchRule).where(
                    CollectionAgentMatchRule.id == rule_id,
                    CollectionAgentMatchRule.collection_agent_id == id,
                )
            ).first()
            if not rule:
                raise HTTPException(status_code=404, detail="Rule not found")

            session.delete(rule)
            self._bump_revision(session, id)
            touch(session, session.get(CollectionAgent, id))
            session.commit()
        finally:
            session.close()

    # --- Ack ---

    def ack_manifest(self, id: int, payload: CollectionAgentAck) -> AckResult:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")
            agent.acked_revision = payload.config_revision
            agent.acked_at = now_text()
            agent.agent_version = payload.agent_version
            agent.build_id = payload.build_id
            agent.build_ref = payload.build_ref
            session.commit()
            return AckResult(
                id=agent.id,
                acked_revision=agent.acked_revision,
                acked_at=agent.acked_at,
            )
        finally:
            session.close()

    def report_results(self, id: int, payload: CollectionResultsUpload) -> CollectionResultsAccepted:
        """What the agent found when it last tried each node. Nodes that are not in the inventory are named in the
        answer and left out; a node named twice counts once, with the last result."""
        session = next(self.db.get_session())
        try:
            if session.get(CollectionAgent, id) is None:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")
            results = {result.node_id: result for result in payload.results}
            known = set(session.exec(select(Node.id).where(Node.id.in_(list(results)))).all()) if results else set()
            now = datetime.now(UTC)
            for node_id in sorted(known):
                record(session, results[node_id], now, id)
            session.commit()
            return CollectionResultsAccepted(accepted=len(known), unknown_nodes=sorted(set(results) - known))
        finally:
            session.close()

    def collection_summary(self, id: int) -> AgentCollectionSummary:
        """How many of the nodes this agent made the last attempt on were collected, and why the others were not."""
        session = next(self.db.get_session())
        try:
            if session.get(CollectionAgent, id) is None:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")
            return summary_for(session, id)
        finally:
            session.close()

    # --- Manifest ---

    def get_manifest(self, id: int) -> dict:
        session = next(self.db.get_session())
        try:
            agent = session.get(CollectionAgent, id)
            if not agent:
                raise HTTPException(status_code=404, detail="CollectionAgent not found")

            # Resolve nodes
            node_links = session.exec(
                select(CollectionAgentNodeLink).where(CollectionAgentNodeLink.collection_agent_id == id)
            ).all()
            explicit_ids = {link.node_id for link in node_links}

            rules = session.exec(
                select(CollectionAgentMatchRule).where(CollectionAgentMatchRule.collection_agent_id == id)
            ).all()
            rule_ids = self._resolve_rule_nodes(session, rules)
            all_node_ids = sorted(explicit_ids | rule_ids)

            nodes = session.exec(select(Node).where(Node.id.in_(all_node_ids))).all() if all_node_ids else []

            # Management connections
            mgmt_connections = (
                session.exec(select(ManagementConnection).where(ManagementConnection.node_id.in_(all_node_ids))).all()
                if all_node_ids
                else []
            )

            node_ip_map = {}
            node_conn_type_map = {}
            for conn in mgmt_connections:
                if conn.node_id not in node_ip_map or conn.primary:
                    node_ip_map[conn.node_id] = conn.target_ip
                    node_conn_type_map[conn.node_id] = conn.connection_type.value

            # Assets / asset clusters for NED lookup. asset_ref_id points at
            # different tables depending on asset_ref_type, so split the lookup.
            asset_ids = [n.asset_ref_id for n in nodes if n.asset_ref_type == AssetRefType.asset]
            cluster_ids = [n.asset_ref_id for n in nodes if n.asset_ref_type == AssetRefType.asset_cluster]
            assets = session.exec(select(Asset).where(Asset.id.in_(asset_ids))).all() if asset_ids else []
            clusters = (
                session.exec(select(AssetCluster).where(AssetCluster.id.in_(cluster_ids))).all() if cluster_ids else []
            )
            ref_map = {(AssetRefType.asset, a.id): a for a in assets}
            ref_map.update({(AssetRefType.asset_cluster, c.id): c for c in clusters})

            # Logical nodes for hostname
            ln_ids = [n.logical_node_id for n in nodes]
            logical_nodes = session.exec(select(LogicalNode).where(LogicalNode.id.in_(ln_ids))).all() if ln_ids else []
            ln_map = {ln.id: ln.hostname for ln in logical_nodes}

            # Node ↔ Credential mappings {node_id: {credential_type: credential_id}}
            node_creds = (
                session.exec(select(NodeCredential).where(NodeCredential.node_id.in_(all_node_ids))).all()
                if all_node_ids
                else []
            )
            cred_ids = {nc.credential_id for nc in node_creds}
            cred_map = (
                {c.id: c for c in session.exec(select(Credential).where(Credential.id.in_(cred_ids))).all()}
                if cred_ids
                else {}
            )
            node_cred_map = {}
            for nc in node_creds:
                cred = cred_map.get(nc.credential_id)
                if cred:
                    node_cred_map.setdefault(nc.node_id, {})[cred.credential_type] = nc.credential_id

            targets = []
            for node in nodes:
                ref = ref_map.get((node.asset_ref_type, node.asset_ref_id))
                targets.append(
                    {
                        "node_id": node.id,
                        "hostname": ln_map.get(node.logical_node_id),
                        "target_ip": node_ip_map.get(node.id),
                        "connection_type": node_conn_type_map.get(node.id),
                        "ned_id": ref.ned_id if ref else None,
                        "vendor": getattr(ref, "vendor", None),
                        "os": getattr(ref, "os", None),
                        "credentials": node_cred_map.get(node.id, {}),
                    }
                )

            # Update poll timestamp
            agent.last_manifest_poll = now_text()
            session.commit()

            return {
                "agent_id": agent.id,
                "name": agent.name,
                "config_revision": agent.config_revision or 0,
                "interval_seconds": agent.interval_seconds,
                "enabled": agent.enabled,
                "targets": targets,
            }
        finally:
            session.close()
