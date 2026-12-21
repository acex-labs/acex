from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends


def create_router(automation_engine):
    router = APIRouter(prefix=BASE_URL, tags=["Auth"], dependencies=[_auth.ANY_TOKEN])

    @router.get("/auth/config")
    def get_auth_config():
        if not _auth.OIDC_ISSUER_URL:
            return {"enabled": False}
        return {
            "enabled": True,
            "authority": _auth.OIDC_ISSUER_URL,
            "client_id": _auth.OIDC_AUDIENCE,
        }

    @router.get("/auth/permissions")
    def get_permissions():
        """What the API lets a caller do, as this installation is set up: the permissions that routes need, the modes
        of the checks, where in the token the roles are read and, when the settings name roles, what each holds. For
        whoever makes the roles in the identity provider."""
        return _auth.authorization_overview()

    @router.get("/auth/me")
    def get_me(user: dict = Depends(_auth.get_current_user)):  # noqa: B008
        """Who the caller is, every role their token lists, also those that give nothing, and the permissions the
        roles give, each with the roles that give it. Whether a permission is checked at all is in
        `GET /auth/permissions`."""
        return _auth.caller_overview(user)

    return router
