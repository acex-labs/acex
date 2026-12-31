from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.ssh_sessions import SshSessionError
from acex.ssh_sessions.key_step import HEADER as KEY_TOKEN_HEADER
from acex_devkit.models.ssh_session import SshSession, SshSessionRequest
from fastapi import APIRouter, Depends, Header, HTTPException

_SESSION = Depends(_auth.require_permission("operations.session"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/inventory")
    manager = automation_engine.ssh_sessions

    @router.post(
        "/node_instances/{id}/ssh_sessions",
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
        """
        try:
            return await manager.open(id, request, user, access_token, key_token)
        except SshSessionError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc), headers=exc.headers) from exc

    return router
