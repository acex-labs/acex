"""Every route of the API names the permission it needs, so that the identity provider decides who may call it.

The framework names no roles and applies no rules of its own: it only makes sure there is nothing a token can call
without a permission that whoever runs the installation can give or withhold. The few routes that only say what the
installation is take any valid token, and say so (`ANY_TOKEN`); the public ones take none.
"""

import re

import pytest
from acex.api import auth
from acex.automation_engine.automationengine import AutomationEngine
from acex.database import Connection
from acex.settings import Settings
from cryptography.fernet import Fernet
from fastapi.routing import APIRoute, APIWebSocketRoute

#: AI Ops mounts its routes only when it is configured.
AI_OPS = {
    "ACEX_AI_OPS_PROVIDERS__LOCAL__BASE_URL": "http://l",
    "ACEX_AI_OPS_PROVIDERS__LOCAL__API_KEY": "lk",
    "ACEX_AI_OPS_PROVIDERS__LOCAL__MODELS": "m",
    "ACEX_AI_OPS_CHAINS__DEFAULT": "local/m",
}


@pytest.fixture(scope="module")
def routes(tmp_path_factory):
    with pytest.MonkeyPatch.context() as env:
        env.chdir(tmp_path_factory.mktemp("db"))
        env.setenv("ACEX_CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
        for key, value in AI_OPS.items():
            env.setenv(key, value)
        app = AutomationEngine(db_connection=Connection(), settings=Settings(dev=True)).create_app()
        found = list(RouteWalk(app.routes))
        auth.set_dev_mode(False)
    return found


class RouteWalk:
    """The routes of an app, also those of routers that newer FastAPI keeps wrapped."""

    def __init__(self, routes):
        self.routes = routes

    def __iter__(self):
        for route in self.routes:
            if isinstance(route, (APIRoute, APIWebSocketRoute)):
                yield route
            elif original := getattr(route, "original_router", None):
                yield from RouteWalk(original.routes)


class Rule:
    """What a route asks of its caller, read from its dependencies however deep."""

    def __init__(self, route):
        self.permissions: list[str] = []
        self.open = False
        self.read(route.dependant)

    def read(self, dependant) -> None:
        for sub in getattr(dependant, "dependencies", []):
            if name := getattr(sub.call, "permission", None):
                self.permissions.append(name)
            self.open = self.open or getattr(sub.call, "open", False)
            self.read(sub)


def _public(route) -> bool:
    """Whether the route is one of those that take no token, tried with a value in place of each path parameter."""
    return auth._is_public(re.sub(r"\{[^}]+\}", "1", route.path))


def _named(route) -> str:
    methods = ",".join(sorted(getattr(route, "methods", None) or ["WS"]))
    return f"{methods} {route.path}"


class TestEveryRoute:
    def should_be_found(self, routes):
        assert len(routes) > 200

    def should_need_a_permission_unless_it_is_open_or_public(self, routes):
        missing = [
            _named(route)
            for route in routes
            if not _public(route) and not Rule(route).permissions and not Rule(route).open
        ]
        assert missing == [], "a route without a permission: give it one, or ANY_TOKEN if it only describes ACEX"

    def should_not_be_both_open_and_guarded(self, routes):
        both = [_named(route) for route in routes if Rule(route).open and Rule(route).permissions]
        assert both == []

    def should_keep_the_open_routes_few(self, routes):
        open_routes = sorted(route.path for route in routes if Rule(route).open and not _public(route))
        assert open_routes == [
            "/api/v1/audit/trail",
            "/api/v1/audit/usage/access",
            "/api/v1/auth/me",
            "/api/v1/auth/permissions",
            "/api/v1/changelog",
            "/api/v1/health",
            "/api/v1/health/about",
        ]
