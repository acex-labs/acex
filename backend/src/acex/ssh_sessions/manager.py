import asyncio
import ipaddress
import logging
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from acex.api import auth
from acex.audit import AuditLog
from acex.models import Site
from acex.settings.ssh_sessions import SshSessionSettings
from acex.ssh_sessions import certificate as certificates
from acex.ssh_sessions.agent_queue import ask_agent
from acex.ssh_sessions.errors import SshSessionError
from acex.ssh_sessions.key_step import KeyStep
from acex.ssh_sessions.store import PURGE_EVERY, SshSessionStore
from acex.ssh_sessions.vault import VaultSigner
from acex_devkit.models.ssh_session import (
    SshSession,
    SshSessionAttach,
    SshSessionCommands,
    SshSessionInfo,
    SshSessionList,
    SshSessionLogin,
    SshSessionRecord,
    SshSessionRequest,
)
from fastapi import HTTPException
from sqlmodel import select

logger = logging.getLogger("acex.ssh_sessions")

#: The port the agent dials on the device. The agent takes 22 and 443; a management connection holds no port, and
#: its type is SSH.
SSH_PORT = 22

#: How many sessions may be waiting for the answer of an agent at once, in all and for one agent. Each waits in a thread
#: for as long as the agent is silent (up to the reply timeout), and the threads are ones of its own: an agent that does
#: not answer must not take the threads that the rest of the API runs in. One key login is good for any number of
#: requests, so the limit is here and not in the login.
MAX_WAITING = 8
MAX_WAITING_PER_AGENT = 3

#: The credential types a login to a device can come from, the first that a node has: a user name and a password, or a
#: user name and a key.
LOGIN_TYPES = ("userpass", "ssh_key")


class SshSessionManager:
    """Opens an SSH session for a person to a node: checks that the person has just used their security key (a second
    login, whose token comes with the request), that the node can be reached through the agent of its site, gets the
    person's key signed by Vault as the person, hands the certificate to the agent and the person what they need to
    connect. Every session that gets this far is audited, with how it went. The key and the certificate are not.

    A session can end in the session proxy instead of at the device. The proxy is a service of its own that the person's
    ssh reaches through the broker. It asks ACEX who the session is for and for the login of the node (`attach`, once,
    and only for the proxy), writes the lines typed with `record` and says when it is over with `close`."""

    def __init__(
        self,
        settings: SshSessionSettings,
        db,
        audit: AuditLog,
        node_instances,
        signer: VaultSigner | None = None,
        ask=ask_agent,
        key_step: KeyStep | None = None,
        credentials=lambda: None,
        store: SshSessionStore | None = None,
    ):
        self.settings = settings
        self.db = db
        self.audit = audit
        self.node_instances = node_instances
        self.signer = signer or VaultSigner(settings)
        self.key_step = key_step or KeyStep(settings)
        self.ask = ask
        #: Gives the credential store, which is set up after this manager is made.
        self.credentials = credentials
        self.store = store or SshSessionStore(db)
        self._pool = ThreadPoolExecutor(max_workers=MAX_WAITING, thread_name_prefix="ssh-agent")
        self._waiting: dict[str, int] = {}
        self._waiting_lock = threading.Lock()
        self._purger: asyncio.Task | None = None

    def start(self) -> None:
        """Remove the sessions older than the retention, and their lines, every hour, in a thread of its own and
        whether or not a session is opened."""
        if self._purger is None:
            self._purger = asyncio.create_task(self._purge_loop())

    def stop(self) -> None:
        if self._purger is not None:
            self._purger.cancel()
            self._purger = None

    async def _purge_loop(self) -> None:
        while True:
            days = self.settings.record_retention_days
            try:
                removed = await asyncio.to_thread(self.store.purge, days)
                if removed:
                    logger.info(f"[ssh] removed {removed} sessions and their lines, older than {days} days")
            except Exception:
                logger.exception("[ssh] old sessions could not be removed")
            await asyncio.sleep(PURGE_EVERY)

    async def open(
        self, node_id: int, request: SshSessionRequest, user: dict, access_token: str | None, key_token: str | None
    ) -> SshSession:
        actor = auth.actor_of(user)
        self._require_ready(access_token)

        node = await self.node_instances.get(node_id)
        hostname = node.logical_node.hostname
        target = self._target_of(node)
        agent_id = self._agent_of(node.logical_node.site)
        mode = self._mode_of(request.mode, node)
        await self._require_the_key_login(key_token, user, actor, node, hostname)

        session_id = secrets.token_hex(16)
        try:
            session = await self._open(session_id, agent_id, target, request, key_token, mode)
            if mode == "proxy":
                self.store.create(
                    session_id, actor, node.id, hostname, agent_id, target, mode, expires_at=session.expires_at
                )
        except SshSessionError as exc:
            self._record(
                actor,
                "ssh_session.failed",
                node,
                f"{actor} could not open SSH session {session_id} to {hostname}: {exc}",
            )
            raise
        except Exception:
            logger.exception(f"[ssh] opening SSH session {session_id} to {hostname} failed in a way nobody foresaw")
            self._record(
                actor,
                "ssh_session.failed",
                node,
                f"{actor} could not open SSH session {session_id} to {hostname}: it failed in a way nobody foresaw, "
                "which is in the log of ACEX",
            )
            raise
        try:
            self._record(
                actor,
                "ssh_session.opened",
                node,
                f"{actor} opened SSH session {session_id} to {hostname} through the agent {agent_id}"
                + (", ending in the session proxy" if mode == "proxy" else ""),
                required=True,
            )
        except SshSessionError:
            # As with the login of the proxy: nothing goes out that cannot be written down. The certificate is not
            # handed to the person, and a session that was made for the proxy is ended.
            if mode == "proxy":
                await asyncio.to_thread(self.store.close, session_id, "audit_unavailable")
            raise
        return session

    async def _require_the_key_login(self, key_token: str | None, user: dict, actor: str, node, hostname: str) -> None:
        """The key login is asked for last of the checks that the node decides: a person is not sent to use their
        security key for a node that cannot be had a session to. A key login that is another person's is a refusal that
        is written down, since it is what a stolen token looks like."""
        try:
            await self.key_step.verify(key_token, user)
        except SshSessionError as exc:
            if exc.status == 403:
                logger.warning(f"[ssh] {actor} was refused a session to {hostname}: {exc}")
                self._record(
                    actor, "ssh_session.refused", node, f"{actor} could not open an SSH session to {hostname}: {exc}"
                )
            raise

    async def _open(
        self, session_id: str, agent_id: str, target: str, request: SshSessionRequest, key_token: str, mode: str
    ) -> SshSession:
        settings = self.settings
        self._reserve_a_wait(agent_id)
        waiting = False
        try:
            if mode == "proxy":
                line = await self.signer.sign(
                    key_token,
                    request.public_key,
                    session_id,
                    target,
                    ttl_seconds=settings.proxy_certificate_ttl_seconds,
                    extensions={settings.mode_extension: certificates.PROXY_MODE},
                )
                certificate = certificates.check(
                    line, session_id, settings.target_extension, target, mode_extension=settings.mode_extension
                )
            else:
                line = await self.signer.sign(key_token, request.public_key, session_id, target)
                certificate = certificates.check(line, session_id, settings.target_extension, target)
            future = self._pool.submit(
                self._ask_and_let_go,
                agent_id,
                settings.rabbitmq,
                agent_id,
                session_id,
                line,
                float(settings.reply_timeout_seconds),
                settings.reply_queue_prefix,
            )
            waiting = True
            await asyncio.wrap_future(future)
        finally:
            if not waiting:
                self._let_go_of_a_wait(agent_id)
        return SshSession(
            session_id=session_id,
            agent_id=agent_id,
            broker=settings.broker,
            broker_host_key=settings.broker_host_key,
            certificate=line,
            expires_at=certificate.valid_before,
            mode=mode,
            proxy_host_key=settings.proxy_host_key if mode == "proxy" else None,
        )

    def _reserve_a_wait(self, agent_id: str) -> None:
        """Count a session that is being opened, or refuse it when as many as may are waiting for that agent or in all.
        The count goes down when the thread that waits is done, and not when the request that started it is, so a
        caller who gives up does not free a place that a thread still holds."""
        with self._waiting_lock:
            if sum(self._waiting.values()) >= MAX_WAITING or self._waiting.get(agent_id, 0) >= MAX_WAITING_PER_AGENT:
                raise SshSessionError(
                    503,
                    f"Sessions are waiting for the agent {agent_id} already, and it has not answered: "
                    "try again in a moment",
                )
            self._waiting[agent_id] = self._waiting.get(agent_id, 0) + 1

    def _let_go_of_a_wait(self, agent_id: str) -> None:
        with self._waiting_lock:
            left = self._waiting.get(agent_id, 0) - 1
            if left > 0:
                self._waiting[agent_id] = left
            else:
                self._waiting.pop(agent_id, None)

    def _ask_and_let_go(self, agent_id: str, *arguments):
        try:
            return self.ask(*arguments)
        finally:
            self._let_go_of_a_wait(agent_id)

    def _mode_of(self, wanted: str, node) -> str:
        """Whether the session ends in the proxy: it does when the proxy is set up and the node has a stored login,
        unless a person asks for a tunnel. Asking for the proxy when it cannot be had is refused, not a tunnel."""
        if wanted == "tunnel":
            return "tunnel"
        settings = self.settings
        has_login = self._login_ref(node) is not None
        if wanted == "proxy":
            if not settings.proxy_configured:
                raise SshSessionError(
                    409,
                    "Sessions through the session proxy are not set up: set ACEX_SSH_SESSIONS_MODE_EXTENSION and "
                    "ACEX_SSH_SESSIONS_PROXY_HOST_KEY",
                )
            if not has_login:
                raise SshSessionError(409, "The node has no stored login (a userpass or ssh_key credential)")
            return "proxy"
        return "proxy" if settings.proxy_configured and has_login else "tunnel"

    @staticmethod
    def _login_ref(node):
        """The credential of the node that a login to the device is made with: the first of a kind that one is made
        with, by the order of LOGIN_TYPES and then by id."""
        refs = [c for c in (getattr(node, "credentials", None) or []) if c.credential_type in LOGIN_TYPES]
        refs.sort(key=lambda c: (LOGIN_TYPES.index(c.credential_type), c.id))
        return refs[0] if refs else None

    async def attach(self, session_id: str, user: dict) -> SshSessionAttach:
        """What the session proxy needs to serve a session: who it is for, which device, until when, and the login.
        Taken once, and only by a caller other than the person the session is for. The login is fetched before the
        session is marked as taken, so that a login that cannot be had leaves the session free to try again."""
        caller = auth.actor_of(user)
        info = await asyncio.to_thread(self.store.check_free, session_id)
        if info.actor == caller:
            raise SshSessionError(403, "A session is taken by the session proxy, not by the person it is for")
        node = await self.node_instances.get(info.node_id)
        ref = self._login_ref(node)
        if ref is None:
            raise SshSessionError(409, "The node no longer has a stored login (a userpass or ssh_key credential)")
        login = await self._login_of(ref)
        taken = await asyncio.to_thread(self.store.take, session_id)
        try:
            self._audit(
                caller,
                "ssh_session.attached",
                f"{caller} took SSH session {session_id} of {info.actor} to {info.hostname}",
                info.node_id,
                info.hostname,
                required=True,
            )
            self._audit(
                caller,
                "credential.checked_out",
                f"{caller} was handed the login {ref.name} (credential {ref.id}) of {info.hostname} to use for SSH "
                f"session {session_id} of {info.actor}; it is not shown to anyone",
                ref.id,
                ref.name,
                subject_type="credential",
                required=True,
            )
        except SshSessionError:
            # No login goes out that cannot be written down. The session is spent: the person opens another.
            await asyncio.to_thread(self.store.close, session_id, "audit_unavailable")
            raise
        return SshSessionAttach(
            session_id=session_id,
            actor=taken.actor,
            node_id=taken.node_id,
            hostname=taken.hostname,
            target=taken.target,
            expires_at=taken.expires_at,
            login=login,
        )

    async def _login_of(self, ref) -> SshSessionLogin:
        store = self.credentials()
        if store is None:
            raise SshSessionError(503, "ACEX has no credential store to take the login from")
        try:
            secret = await asyncio.to_thread(store.get_secret, ref.id)
        except HTTPException as exc:
            raise SshSessionError(exc.status_code, f"The login of the node could not be read: {exc.detail}") from exc
        fields = secret.fields
        username = (fields.get("username") or "").strip()
        password = fields.get("password") or None
        key = fields.get("private_key") or None
        if not username or not (password or key):
            raise SshSessionError(
                409, f"The credential {ref.name} has no user name and password or key to log in to a device with"
            )
        return SshSessionLogin(
            credential_id=ref.id,
            credential_name=ref.name,
            credential_type=ref.credential_type,
            username=username,
            password=password if ref.credential_type == "userpass" else None,
            private_key=key if ref.credential_type == "ssh_key" else None,
            passphrase=(fields.get("passphrase") or None) if ref.credential_type == "ssh_key" else None,
        )

    def record(self, session_id: str, records: list[SshSessionRecord]) -> int:
        """Store what was typed. Returns how far the numbers are stored without a gap."""
        return self.store.record(session_id, records)

    def close(self, session_id: str, reason: str, user: dict) -> SshSessionInfo:
        """End the session. The first call writes the audit line; a session that has ended is left as it was."""
        caller = auth.actor_of(user)
        info, closed_now = self.store.close(session_id, reason)
        if closed_now:
            seconds = int((info.closed_at - (info.attached_at or info.opened_at)).total_seconds())
            self._audit(
                caller,
                "ssh_session.closed",
                f"SSH session {session_id} of {info.actor} to {info.hostname} ended: {reason}, after {seconds} s and "
                f"{info.commands} lines typed",
                info.node_id,
                info.hostname,
            )
        return info

    def sessions(
        self, actor: str | None, node_id: int | None, since: datetime | None, limit: int, offset: int
    ) -> SshSessionList:
        return self.store.list(actor=actor, node_id=node_id, since=since, limit=limit, offset=offset)

    def commands(self, session_id: str, after: int, limit: int, reader: str) -> SshSessionCommands:
        """The lines typed in a session. Reading them is itself written to the audit log."""
        found = self.store.commands(session_id, after=after, limit=limit)
        info = self.store.get(session_id)
        self._audit(
            reader,
            "ssh_session.reviewed",
            f"{reader} read the lines typed in SSH session {session_id} of {info.actor} to {info.hostname}",
            info.node_id,
            info.hostname,
        )
        return found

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
        if getattr(ip, "scope_id", None):
            # `fd00::1%text`: the text after the percent sign may be anything, and the address goes to Vault, the agent
            # and the command line of the person's ssh as it is written.
            raise SshSessionError(
                409, f"The management address {address} names an interface, and the agent dials only plain addresses"
            )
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

    def _record(self, actor: str, action: str, node, summary: str, required: bool = False) -> None:
        """One line of the audit log for a session: who, which node, the session and how it went."""
        self._audit(actor, action, summary, node.id, node.logical_node.hostname, required=required)

    def _audit(
        self,
        actor: str,
        action: str,
        summary: str,
        subject_id,
        label: str,
        subject_type: str = "node",
        required: bool = False,
    ) -> None:
        """Write a line of the audit log. A line that is `required` stops what it is the line of when it cannot be
        written; the others are logged and left."""
        session = next(self.db.get_session())
        try:
            self.audit.record(
                session,
                actor,
                action,
                summary[:500],
                subject_type=subject_type,
                subject_id=subject_id,
                subject_label=label,
            )
            session.commit()
        except Exception as exc:
            logger.exception("[ssh] the audit line of a session could not be written")
            if required:
                raise SshSessionError(503, "The audit log cannot be written, so the login is not handed out") from exc
        finally:
            session.close()
