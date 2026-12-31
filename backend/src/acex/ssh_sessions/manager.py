import asyncio
import ipaddress
import logging
import secrets

from acex.api import auth
from acex.audit import AuditLog
from acex.models import Site
from acex.settings.ssh_sessions import SshSessionSettings
from acex.ssh_sessions import certificate as certificates
from acex.ssh_sessions.agent_queue import ask_agent
from acex.ssh_sessions.errors import SshSessionError
from acex.ssh_sessions.key_step import KeyStep
from acex.ssh_sessions.vault import VaultSigner
from acex_devkit.models.ssh_session import SshSession, SshSessionRequest
from sqlmodel import select

logger = logging.getLogger("acex.ssh_sessions")

#: The port the agent dials on the device. The agent takes 22 and 443; a management connection holds no port, and
#: its type is SSH.
SSH_PORT = 22


class SshSessionManager:
    """Opens an SSH session for a person to a node: checks that the person has just used their security key (a second
    login, whose token comes with the request), that the node can be reached through the agent of its site, gets the
    person's key signed by Vault as the person, hands the certificate to the agent and the person what they need to
    connect. Every session that gets this far is audited, with how it went. The key and the certificate are not."""

    def __init__(
        self,
        settings: SshSessionSettings,
        db,
        audit: AuditLog,
        node_instances,
        signer: VaultSigner | None = None,
        ask=ask_agent,
        key_step: KeyStep | None = None,
    ):
        self.settings = settings
        self.db = db
        self.audit = audit
        self.node_instances = node_instances
        self.signer = signer or VaultSigner(settings)
        self.key_step = key_step or KeyStep(settings)
        self.ask = ask

    async def open(
        self, node_id: int, request: SshSessionRequest, user: dict, access_token: str | None, key_token: str | None
    ) -> SshSession:
        actor = auth.actor_of(user)
        self._require_ready(access_token)
        await self.key_step.verify(key_token, user)

        node = await self.node_instances.get(node_id)
        hostname = node.logical_node.hostname
        target = self._target_of(node)
        agent_id = self._agent_of(node.logical_node.site)
        session_id = secrets.token_hex(16)
        try:
            session = await self._open(session_id, agent_id, target, request, key_token)
        except SshSessionError as exc:
            self._record(
                actor,
                "ssh_session.failed",
                node,
                f"{actor} could not open SSH session {session_id} to {hostname}: {exc}",
            )
            raise
        self._record(
            actor,
            "ssh_session.opened",
            node,
            f"{actor} opened SSH session {session_id} to {hostname} through the agent {agent_id}",
        )
        return session

    async def _open(
        self, session_id: str, agent_id: str, target: str, request: SshSessionRequest, key_token: str
    ) -> SshSession:
        settings = self.settings
        line = await self.signer.sign(key_token, request.public_key, session_id, target)
        certificate = certificates.check(line, session_id, settings.target_extension, target)
        await asyncio.to_thread(
            self.ask,
            settings.rabbitmq,
            agent_id,
            session_id,
            line,
            float(settings.reply_timeout_seconds),
            settings.reply_queue_prefix,
        )
        return SshSession(
            session_id=session_id,
            agent_id=agent_id,
            broker=settings.broker,
            broker_host_key=settings.broker_host_key,
            certificate=line,
            expires_at=certificate.valid_before,
        )

    def _require_ready(self, access_token: str | None) -> None:
        if auth.OIDC_ISSUER_URL is None:
            raise SshSessionError(
                503,
                "SSH sessions are made for a person who is logged in, and this installation has no login (OIDC) set up",
            )
        if not self.settings.configured:
            raise SshSessionError(
                503, "SSH sessions are not set up on this installation: set " + ", ".join(self.settings.missing())
            )
        if not access_token:
            raise SshSessionError(401, "Not authenticated")

    @staticmethod
    def _target_of(node) -> str:
        """`ip:port` of the device, from the management connection that the node is reached with. It is put in the
        certificate, so it is never taken from the request."""
        connections = sorted(
            (c for c in node.management_connections if str(c.connection_type) == "ssh"),
            key=lambda c: (not c.primary, c.id),
        )
        address = (connections[0].target_ip or "").strip() if connections else ""
        if not address:
            raise SshSessionError(409, "The node has no SSH management connection with an address")
        try:
            ip = ipaddress.ip_address(address)
        except ValueError as exc:
            raise SshSessionError(
                409, f"The management address {address} is not an IP address, and the agent dials only addresses"
            ) from exc
        if not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise SshSessionError(409, f"The management address {address} is not a private address")
        return f"{ip}:{SSH_PORT}"

    def _agent_of(self, site_name: str | None) -> str:
        if not site_name:
            raise SshSessionError(409, "The node has no site, so no agent is known for it")
        session = next(self.db.get_session())
        try:
            site = session.exec(select(Site).where(Site.name == site_name)).first()
            agent_id = site.ssh_session_agent if site else None
        finally:
            session.close()
        if not agent_id:
            raise SshSessionError(409, f"The site {site_name} names no agent for SSH sessions")
        return agent_id

    def _record(self, actor: str, action: str, node, summary: str) -> None:
        """One line of the audit log for a session: who, which node, the session and how it went."""
        session = next(self.db.get_session())
        try:
            self.audit.record(
                session,
                actor,
                action,
                summary[:500],
                subject_type="node",
                subject_id=node.id,
                subject_label=node.logical_node.hostname,
            )
            session.commit()
        except Exception:
            logger.exception("[ssh] the audit line of a session could not be written")
        finally:
            session.close()
