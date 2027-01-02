from datetime import datetime

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.ssh_sessions import SshSessionError
from acex.ssh_sessions.key_step import HEADER as KEY_TOKEN_HEADER
from acex_devkit.models.ssh_session import (
    SshSession,
    SshSessionAttach,
    SshSessionClose,
    SshSessionCommands,
    SshSessionInfo,
    SshSessionList,
    SshSessionRecorded,
    SshSessionRecords,
    SshSessionRequest,
)
from fastapi import APIRouter, Depends, Header, HTTPException, Query

_SESSION = Depends(_auth.require_permission("operations.session"))
_SERVE = Depends(_auth.require_permission_always("operations.session.serve"))
_REVIEW = Depends(_auth.require_permission("operations.session.review"))


def _refused(exc: SshSessionError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=str(exc), headers=exc.headers)


def create_router(automation_engine):
    router = APIRouter(prefix=BASE_URL)
    manager = automation_engine.ssh_sessions

    @router.post(
        "/inventory/node_instances/{id}/ssh_sessions",
        response_model=SshSession,
        status_code=201,
        tags=["Operations"],
        dependencies=[_SESSION],
    )
    async def open_ssh_session(
        id: int,
        request: SshSessionRequest,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
        access_token: str | None = Depends(_auth.get_bearer_token),  # noqa: B008
        key_token: str | None = Header(default=None, alias=KEY_TOKEN_HEADER),  # noqa: B008
    ) -> SshSession:
        """Open an SSH session to a node, through the agent of its site.

        The person's public key is signed for this one session, with the address of the device inside the
        certificate. The answer holds what the person needs to connect: the session, the broker and its host key, and
        the certificate. The session ends when the certificate does.

        The person's security key is proved by a second login, made just now at the identity provider of the key
        step, whose access token comes in the header `X-Acex-Key-Token`. Without it, or with one that is too old or
        was made with another client, the answer is 401 and `WWW-Authenticate` names where to log in:
        `error="key_login_required"`, `key_issuer`, `key_client_id` and `max_age`. A key login made by another
        person than the caller is 403.

        `mode` in the answer says where the person's ssh ends: `tunnel`, at the device, which asks for its own login,
        or `proxy`, in the session proxy of ACEX, which logs in with the login stored for the node and records the
        lines typed. `proxy` is the answer when the proxy is set up and the node has a stored login, unless the
        request asks for `tunnel`.
        """
        try:
            return await manager.open(id, request, user, access_token, key_token)
        except SshSessionError as exc:
            raise _refused(exc) from exc

    @router.post(
        "/operations/ssh_sessions/{session_id}/attach",
        response_model=SshSessionAttach,
        tags=["Operations"],
        dependencies=[_SERVE],
    )
    async def attach_ssh_session(
        session_id: str,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> SshSessionAttach:
        """Take a session as the session proxy, once: who it is for, which device, until when, and the stored login
        of the node. Only the proxy's service account may call this, and not the person the session is for. The call is
        refused when the session does not exist (404), has ended or was taken (409) or has run out (410)."""
        try:
            return await manager.attach(session_id, user)
        except SshSessionError as exc:
            raise _refused(exc) from exc

    @router.post(
        "/operations/ssh_sessions/{session_id}/records",
        response_model=SshSessionRecorded,
        tags=["Operations"],
        dependencies=[_SERVE],
    )
    def record_ssh_session(session_id: str, body: SshSessionRecords) -> SshSessionRecorded:
        """Write the lines typed in a session, each with its number. A line that is stored is left as it was, so a
        batch may be sent again. The answer is how far from 1 the numbers are stored without a gap."""
        try:
            return SshSessionRecorded(stored_up_to=manager.record(session_id, body.records))
        except SshSessionError as exc:
            raise _refused(exc) from exc

    @router.post(
        "/operations/ssh_sessions/{session_id}/close",
        response_model=SshSessionInfo,
        tags=["Operations"],
        dependencies=[_SERVE],
    )
    def close_ssh_session(
        session_id: str,
        body: SshSessionClose,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> SshSessionInfo:
        """Say that a session is over, and why. Only the first call counts and is written to the audit log."""
        try:
            return manager.close(session_id, body.reason, user)
        except SshSessionError as exc:
            raise _refused(exc) from exc

    @router.get(
        "/operations/ssh_sessions",
        response_model=SshSessionList,
        tags=["Operations"],
        dependencies=[_REVIEW],
    )
    def list_ssh_sessions(
        actor: str | None = None,
        node_id: int | None = None,
        since: datetime | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> SshSessionList:
        """The sessions that went through the session proxy, the latest first."""
        return manager.sessions(actor, node_id, since, limit, offset)

    @router.get(
        "/operations/ssh_sessions/{session_id}/commands",
        response_model=SshSessionCommands,
        tags=["Operations"],
        dependencies=[_REVIEW],
    )
    def ssh_session_commands(
        session_id: str,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=500, ge=1, le=2000),
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> SshSessionCommands:
        """The lines typed in a session, in order. They are what the proxy could tell from the keystrokes, with the
        secrets it knows of replaced: a line edited with tab completion or the history of the device may not read as it
        did there. That this is read is written to the audit log."""
        try:
            return manager.commands(session_id, after, limit, _auth.actor_of(user))
        except SshSessionError as exc:
            raise _refused(exc) from exc

    return router
