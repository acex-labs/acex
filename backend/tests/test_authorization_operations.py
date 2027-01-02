"""Running commands on devices, reading what they answered and getting the broker's login each need a permission. They
are not for every valid token.

Each route asks for one permission, and a token holds it when it lists it among its roles. The backend names no roles:
which permissions go together, and who gets them, is decided where the roles are made, in the identity provider. Where
that cannot make a role of permissions, the settings can list what a role holds.

The rules have a setting of their own, ACEX_AUTHZ_OPERATIONS_MODE, off by default whatever the mode of reading a device
login is. Like that one it has three modes: off (nothing is checked), log (what would be refused is logged) and enforce
(refused with 403).
"""

import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from acex.api import auth
from acex.api.routers import credentials, operation_runs, workers, workflows
from acex.jobs import JobManager, JobTypeRegistry, registry
from acex.operations import ACTIONS
from acex.permissions import PERMISSIONS, expand
from acex.settings import AuthorizationSettings, RabbitMQSettings, Settings
from acex_devkit.models.job import JobState
from acex_devkit.models.ned import Capabilities
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

ISSUER = "https://keycloak.example/realms/acex"
KEYCLOAK_CLAIMS = ("realm_access.roles", "resource_access.{audience}.roles")
API = "/api/v1"
DEV_REALM = Path(__file__).resolve().parents[2] / "keycloak" / "realm-export.json"

#: Roles as an installation can make them in its identity provider, and as the realm of the Docker Compose setup does:
#: `acex-admin` for people, `acex-viewer` for people who only read, and `acex-service` for the agents and workers. What
#: each holds is spelled out here, so that the tests say who gets past what: a person everything but what only machines
#: do, and the agents and workers what they call.
PERSON_HOLDS = frozenset(name for name, permission in PERMISSIONS.items() if not permission.machine)
VIEWER_HOLDS = frozenset(name for name in PERMISSIONS if name.endswith(".read"))
SERVICE_HOLDS = frozenset(
    {
        "nodes.read",
        "configurations.report",
        "drivers.read",
        "credentials.reveal",
        "workflows.runs.read",
        "workers.connect",
        "workers.report",
        "notifications.report",
        "vulnerabilities.read",
        "vulnerabilities.write",
        "observability.read",
        "observability.report",
        "observability.secrets.reveal",
        "oper.report",
        "collection.read",
        "collection.report",
        "ztp.read",
        "ai.agents.report",
    }
)
#: The session proxy holds the one permission that lets it take the login of a device for a session, and nothing else.
SESSION_PROXY_HOLDS = frozenset({"operations.session.serve"})


def _keycloak(sub: str, roles: dict[str, frozenset[str]], **claims) -> dict:
    """The claims Keycloak gives someone who has realm roles made of permissions: each role by its name among the realm
    roles, where it counts for nothing, and the permissions the roles are made of as roles of the client `acex`."""
    return {
        "sub": sub,
        "realm_access": {"roles": ["offline_access", *roles]},
        "resource_access": {"acex": {"roles": sorted(frozenset().union(*roles.values()))}},
        **claims,
    }


NO_ROLES = {"sub": "alice", "aud": "acex"}
PERSON = _keycloak("alice", {"acex-admin": PERSON_HOLDS})
#: A person who may order commands and look at jobs, but not at the jobs of other people.
OWN_JOBS_ONLY = _keycloak(
    "bob-sub", {"acex-operator": frozenset({"operations.execute", "operations.jobs"})}, preferred_username="bob"
)
WORKER = _keycloak("svc", {"acex-service": SERVICE_HOLDS}, azp="acex-worker")
BOTH = _keycloak("carol", {"acex-admin": PERSON_HOLDS, "acex-service": SERVICE_HOLDS})
#: The names of the two roles and nothing else, as a realm that has not made them of permissions gives them.
NAMES_ONLY = {"sub": "bob", "realm_access": {"roles": ["acex-admin", "acex-service", "acex-viewer"]}}
TOKENS = {"none": NO_ROLES, "names": NAMES_ONLY, "person": PERSON, "worker": WORKER, "both": BOTH}
HOLDS = {
    "person": PERSON_HOLDS,
    "worker": SERVICE_HOLDS,
    "both": PERSON_HOLDS | SERVICE_HOLDS,
    "none": frozenset(),
    "names": frozenset(),
}

#: What each route needs. Spelled out here, apart from the routers, so that changing a rule there fails a test until the
#: decision is made here too. Paths are the routers' own.
POLICY: dict[tuple[str, str], str] = {
    # Ordering a run puts commands or configuration on devices; its report holds what they answered.
    ("POST", f"{API}/operations/execute"): "operations.execute",
    ("POST", f"{API}/operations/patch/render"): "operations.inspect",
    ("POST", f"{API}/operations/patch/apply"): "operations.apply",
    **{("POST", f"{API}/operations/actions/{action.name}"): "operations.inspect" for action in ACTIONS},
    ("GET", f"{API}/operations/runs"): "operations.runs.read",
    ("GET", f"{API}/operations/runs/{{run_id}}"): "operations.runs.read",
    ("GET", f"{API}/operations/runs/{{run_id}}/report"): "operations.runs.read",
    # Workflows are stored commands: changing one changes what the next run sends.
    ("POST", f"{API}/operations/workflows"): "workflows.write",
    ("PATCH", f"{API}/operations/workflows/{{workflow_id}}"): "workflows.write",
    ("DELETE", f"{API}/operations/workflows/{{workflow_id}}"): "workflows.write",
    ("POST", f"{API}/operations/workflows/{{workflow_id}}/runs"): "workflows.run",
    ("POST", f"{API}/operations/workflows/runs/{{run_id}}/continue"): "workflows.run",
    ("POST", f"{API}/operations/workflows/runs/{{run_id}}/stop"): "workflows.run",
    ("DELETE", f"{API}/operations/workflows/runs/{{run_id}}"): "workflows.run",
    # What a run shows: the workers read a run and its artifacts to run its later steps; the runs of everyone, and
    # what the nodes answered in a step, are for people.
    ("GET", f"{API}/operations/workflows/runs"): "workflows.runs.browse",
    ("GET", f"{API}/operations/workflows/runs/{{run_id}}"): "workflows.runs.read",
    ("GET", f"{API}/operations/workflows/runs/{{run_id}}/steps/{{job_id}}"): "workflows.runs.browse",
    ("GET", f"{API}/operations/workflows/runs/{{run_id}}/artifacts"): "workflows.runs.read",
    # Reading what there is to order and how a workflow is built changes and shows nothing of the devices.
    ("GET", f"{API}/operations/patch/tree"): "operations.read",
    ("GET", f"{API}/operations/actions"): "operations.read",
    ("GET", f"{API}/workers/job_types"): "operations.read",
    ("POST", f"{API}/operations/workflows/check"): "workflows.read",
    ("GET", f"{API}/operations/workflows"): "workflows.read",
    ("GET", f"{API}/operations/workflows/{{workflow_id}}"): "workflows.read",
    # What a worker does.
    ("POST", f"{API}/workers/connect"): "workers.connect",
    ("PATCH", f"{API}/workers/jobs/{{job_id}}"): "workers.report",
    # What people do with jobs.
    ("GET", f"{API}/workers/jobs"): "operations.jobs",
    ("GET", f"{API}/workers/jobs/{{job_id}}"): "operations.jobs",
    ("POST", f"{API}/workers/jobs/{{job_id}}/requeue"): "operations.jobs",
    ("POST", f"{API}/workers/jobs/{{job_id}}/cancel"): "operations.jobs",
    ("DELETE", f"{API}/workers/jobs"): "operations.jobs",
    ("DELETE", f"{API}/workers/jobs/{{job_id}}"): "operations.jobs",
}

#: Routes of the same routers that stay open to every valid token: they answer from the code or from saved
#: definitions and reach no device.
#: Routes of these routers that need no permission: none, since every route names one.
OPEN: set[tuple[str, str]] = set()


@pytest.fixture(autouse=True)
def _reset_auth():
    yield
    auth.configure(None)
    auth.configure_authorization("off", KEYCLOAK_CLAIMS)


def _configure(
    operations_mode: str,
    mode: str = "off",
    issuer: str | None = ISSUER,
    bundles: dict | None = None,
    roles_claims=KEYCLOAK_CLAIMS,
) -> None:
    auth.configure(issuer, "acex")
    auth.configure_authorization(mode, roles_claims, operations_mode, bundles)


def _app(engine, describe: bool = False) -> FastAPI:
    """The three routers in an app, which keeps them in `app.state.routers` to look at. The application describes the
    rules of each router before it includes it, and `describe` does the same."""
    app = FastAPI()
    app.state.routers = [module.create_router(engine) for module in (operation_runs, workers, workflows)]
    for router in app.state.routers:
        if describe:
            auth.describe_permission_rules(router)
        app.include_router(router)
    return app


@pytest.fixture
def stub_app(monkeypatch) -> FastAPI:
    """The three routers over an engine that answers anything, for what happens before a handler runs."""
    monkeypatch.setattr(operation_runs, "NEDManager", MagicMock)
    return _app(MagicMock())


def _routes(app: FastAPI):
    """The routes of the routers the app includes: an app keeps an included router as it is, not as its routes."""
    return [route for router in app.state.routers for route in router.routes if isinstance(route, APIRoute)]


def _as(app: FastAPI, claims: dict) -> TestClient:
    app.dependency_overrides[auth.get_current_user] = lambda: claims
    return TestClient(app, raise_server_exceptions=False)


def _call(client: TestClient, method: str, template: str):
    return client.request(method, re.sub(r"\{[^}]+\}", "1", template), json={})


#: The routes that give a caller who also holds `operations.jobs.all` the jobs of other people, where the others are
#: given only their own. Spelled out apart from the routers, like POLICY, so that a change there is a decision here.
WIDER_WITH = {
    ("GET", f"{API}/workers/jobs"),
    ("GET", f"{API}/workers/jobs/{{job_id}}"),
    ("POST", f"{API}/workers/jobs/{{job_id}}/requeue"),
    ("POST", f"{API}/workers/jobs/{{job_id}}/cancel"),
    ("DELETE", f"{API}/workers/jobs"),
    ("DELETE", f"{API}/workers/jobs/{{job_id}}"),
}

ROUTES = sorted(POLICY.items())
IDS = [f"{method} {path.removeprefix(API)}" for (method, path), _ in ROUTES]


class TestWhichRoutes:
    def should_have_a_rule_for_every_route_that_runs_or_reads_a_run(self, stub_app):
        guarded, unguarded = {}, set()
        for route in _routes(stub_app):
            permissions = [d.dependency.permission for d in route.dependencies if hasattr(d.dependency, "permission")]
            for method in route.methods:
                if permissions:
                    guarded[(method, route.path)] = permissions[0]
                else:
                    unguarded.add((method, route.path))

        assert guarded == POLICY
        # A route added later has to be put in one list or the other.
        assert unguarded == OPEN

    def should_belong_to_the_operations_group(self, stub_app):
        for route in _routes(stub_app):
            for dependency in route.dependencies:
                if hasattr(dependency.dependency, "permission"):
                    assert PERMISSIONS[dependency.dependency.permission].group == "operations"

    def should_ask_each_route_for_one_permission(self, stub_app):
        for route in _routes(stub_app):
            asked = [d.dependency.permission for d in route.dependencies if hasattr(d.dependency, "permission")]
            assert len(asked) <= 1, route.path


class TestTheRolesOfTheDevRealm:
    """The realm of the Docker Compose setup makes its roles in Keycloak, as an installation does, of permissions and of
    the patterns that cover them."""

    @pytest.fixture
    def realm(self) -> dict:
        return json.loads(DEV_REALM.read_text())

    def should_hold_what_these_tests_give_a_person_a_viewer_and_a_worker(self, realm):
        made = {role["name"]: expand(role["composites"]["client"]["acex"]) for role in realm["roles"]["realm"]}
        assert made == {
            "acex-admin": PERSON_HOLDS,
            "acex-viewer": VIEWER_HOLDS,
            "acex-service": SERVICE_HOLDS,
            "acex-session-proxy": SESSION_PROXY_HOLDS,
        }
        assert all(role["composite"] is True for role in realm["roles"]["realm"])

    def should_hold_every_permission_between_them(self):
        # A permission added later goes into one of them, or nobody in that setup gets past its routes.
        assert PERSON_HOLDS | SERVICE_HOLDS | SESSION_PROXY_HOLDS == set(PERMISSIONS)

    def should_be_given_to_the_user_and_to_the_agents_of_that_realm(self, realm):
        given = {user["username"]: user["realmRoles"] for user in realm["users"]}
        assert given == {
            "admin": ["acex-admin"],
            "viewer": ["acex-viewer"],
            "service-account-acex-agents": ["acex-service"],
            "service-account-acex-session-proxy": ["acex-session-proxy"],
        }


class TestOff:
    @pytest.mark.parametrize("token", TOKENS)
    @pytest.mark.parametrize(("method", "path"), [key for key, _ in ROUTES], ids=IDS)
    def should_let_every_token_through_as_before(self, stub_app, method, path, token):
        _configure("off")
        assert _call(_as(stub_app, TOKENS[token]), method, path).status_code not in (401, 403)

    def should_not_follow_the_mode_of_reading_a_login(self, stub_app):
        # The credentials rule is switched on; this one is not asked for, so nothing changes for it.
        _configure("off", mode="enforce")
        assert _call(_as(stub_app, NO_ROLES), "POST", f"{API}/operations/execute").status_code not in (401, 403)
        assert _call(_as(stub_app, NO_ROLES), "POST", f"{API}/workers/connect").status_code not in (401, 403)

    def should_be_the_default_of_the_setting(self, monkeypatch):
        monkeypatch.delenv("ACEX_AUTHZ_OPERATIONS_MODE", raising=False)
        assert AuthorizationSettings().operations_mode == "off"


class TestEnforce:
    @pytest.mark.parametrize("token", TOKENS)
    @pytest.mark.parametrize(("method", "path"), [key for key, _ in ROUTES], ids=IDS)
    def should_refuse_a_token_without_the_permission_and_only_that(self, stub_app, method, path, token):
        _configure("enforce")
        needed = POLICY[(method, path)]
        response = _call(_as(stub_app, TOKENS[token]), method, path)
        if needed in HOLDS[token]:
            assert response.status_code not in (401, 403)
        else:
            assert response.status_code == 403
            assert needed in response.json()["detail"]

    def should_name_the_permission_a_route_needs(self, stub_app):
        _configure("enforce")
        refused = _call(_as(stub_app, NO_ROLES), "POST", f"{API}/operations/execute")
        assert refused.json()["detail"] == "Requires the permission operations.execute"
        refused = _call(_as(stub_app, NAMES_ONLY), "POST", f"{API}/operations/workflows/runs/1/continue")
        assert refused.json()["detail"] == "Requires the permission workflows.run"
        refused = _call(_as(stub_app, NO_ROLES), "GET", f"{API}/operations/workflows/runs/1/artifacts")
        assert refused.json()["detail"] == "Requires the permission workflows.runs.read"

    def should_name_the_roles_of_the_settings_that_hold_it_as_well(self, stub_app):
        _configure("enforce", bundles={"planner": ["operations.inspect"], "night-shift": ["operations.*"]})
        refused = _call(_as(stub_app, NO_ROLES), "POST", f"{API}/operations/patch/render")
        assert refused.json()["detail"] == (
            "Requires the permission operations.inspect (held by the roles night-shift, planner)"
        )
        refused = _call(_as(stub_app, NO_ROLES), "POST", f"{API}/workers/connect")
        assert refused.json()["detail"] == "Requires the permission workers.connect"

    def should_not_know_a_role_by_its_name(self, stub_app):
        # `acex-admin` and `acex-service` let a token in only where a realm makes them of permissions.
        _configure("enforce")
        named = _as(stub_app, NAMES_ONLY)
        assert all(_call(named, method, path).status_code == 403 for method, path in POLICY)

    def should_let_a_worker_read_a_run_and_its_artifacts_but_not_look_through_the_runs(self, stub_app):
        _configure("enforce")
        worker = _as(stub_app, WORKER)
        for path in ("runs/1", "runs/1/artifacts"):
            assert _call(worker, "GET", f"{API}/operations/workflows/{path}").status_code not in (401, 403), path
        for path in ("runs", "runs/1/steps/1"):
            refused = _call(worker, "GET", f"{API}/operations/workflows/{path}")
            assert refused.status_code == 403, path
            assert refused.json()["detail"] == "Requires the permission workflows.runs.browse", path

    def should_leave_the_open_routes_open(self, stub_app):
        _configure("enforce")
        client = _as(stub_app, NO_ROLES)
        for method, path in OPEN:
            assert _call(client, method, path).status_code not in (401, 403), (method, path)

    def should_not_follow_the_mode_of_reading_a_login(self, stub_app):
        # Reading a login stays off, and so does nothing else: only this group is switched on.
        _configure("enforce", mode="off")
        assert _call(_as(stub_app, NO_ROLES), "POST", f"{API}/operations/execute").status_code == 403

    def should_read_the_permissions_where_the_settings_say_the_token_lists_them(self, stub_app):
        # Another identity provider than Keycloak: one list of names, or the scope of the token.
        _configure("enforce", roles_claims=("roles",))
        client = _as(stub_app, {"sub": "x", "roles": ["operations.execute"]})
        assert _call(client, "POST", f"{API}/operations/execute").status_code not in (401, 403)
        assert _call(client, "POST", f"{API}/workers/connect").status_code == 403

        _configure("enforce", roles_claims=("scope",))
        client = _as(stub_app, {"sub": "x", "scope": "openid workers.connect workers.report"})
        assert _call(client, "POST", f"{API}/workers/connect").status_code not in (401, 403)
        assert _call(client, "POST", f"{API}/operations/execute").status_code == 403
        assert _call(_as(stub_app, PERSON), "POST", f"{API}/operations/execute").status_code == 403

    def should_not_check_roles_when_there_is_no_issuer(self, stub_app):
        # Dev mode: nobody has a token, so nobody has roles.
        _configure("enforce", issuer=None)
        assert _call(_as(stub_app, {}), "POST", f"{API}/operations/execute").status_code not in (401, 403)


class TestLog:
    @pytest.mark.parametrize("token", TOKENS)
    @pytest.mark.parametrize(("method", "path"), [key for key, _ in ROUTES], ids=IDS)
    def should_let_every_token_through(self, stub_app, method, path, token):
        _configure("log")
        assert _call(_as(stub_app, TOKENS[token]), method, path).status_code not in (401, 403)

    def should_say_what_enforce_would_have_refused_and_which_setting_turns_it_on(self, stub_app, caplog):
        _configure("log")
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            _call(_as(stub_app, NO_ROLES), "POST", f"{API}/operations/execute")
        assert (
            "Would be refused (POST /api/v1/operations/execute): 'alice' does not hold the permission "
            "operations.execute; it lists no roles. Set ACEX_AUTHZ_OPERATIONS_MODE=enforce once every caller has a "
            "role that holds it."
        ) in caplog.text

    def should_say_which_roles_a_token_that_would_be_refused_has(self, stub_app, caplog):
        _configure("log", bundles={"night-shift": ["workers.*"]})
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            _call(_as(stub_app, NAMES_ONLY), "POST", f"{API}/workers/connect")
            _call(_as(stub_app, WORKER), "POST", f"{API}/operations/execute")
        named, worker = (record.getMessage() for record in caplog.records)
        assert (
            "'bob' does not hold the permission workers.connect (held by the roles night-shift); its roles are "
            "acex-admin, acex-service, acex-viewer. Set"
        ) in named
        roles = ", ".join(sorted({"acex-service", "offline_access", *SERVICE_HOLDS}))
        assert f"'acex-worker' does not hold the permission operations.execute; its roles are {roles}. Set" in worker

    def should_say_it_once_per_caller_and_route(self, stub_app, caplog):
        _configure("log")
        client = _as(stub_app, NO_ROLES)
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            for _ in range(5):
                _call(client, "POST", f"{API}/operations/execute")
            _call(client, "DELETE", f"{API}/workers/jobs")
        assert caplog.text.count("Would be refused") == 2

    def should_say_nothing_about_a_token_that_holds_the_permission(self, stub_app, caplog):
        _configure("log")
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            _call(_as(stub_app, PERSON), "POST", f"{API}/operations/execute")
            _call(_as(stub_app, WORKER), "POST", f"{API}/workers/connect")
        assert caplog.text == ""

    def should_name_the_setting_of_reading_a_login_for_that_rule(self, caplog):
        class Engine:
            credential_manager = MagicMock()

        _configure("off", mode="log")
        app = FastAPI()
        app.include_router(credentials.create_router(Engine()))
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            _as(app, NO_ROLES).get(f"{API}/inventory/credentials/1/secret")
        assert "ACEX_AUTHZ_MODE=enforce" in caplog.text and "OPERATIONS" not in caplog.text


def _realm_role(*roles: str) -> dict:
    return {"sub": "someone", "realm_access": {"roles": list(roles)}}


def _allowed_routes(app: FastAPI, claims: dict) -> set[str]:
    """The permissions of the routes a token gets past, as the routes answer it."""
    client = _as(app, claims)
    return {
        permission
        for (method, path), permission in POLICY.items()
        if _call(client, method, path).status_code not in (401, 403)
    }


class TestRolesOfTheInstallation:
    """The roles are the installation's to make: the framework only says which permission a route needs."""

    def should_let_a_role_that_is_a_permission_do_what_it_names(self, stub_app):
        _configure("enforce")
        assert _allowed_routes(stub_app, _realm_role("operations.execute")) == {"operations.execute"}

    def should_read_it_from_a_client_role_of_the_audience_as_keycloak_gives_a_composite_role(self, stub_app):
        _configure("enforce")
        claims = _keycloak("x", {"network-operator": frozenset({"operations.inspect", "operations.runs.read"})})
        assert _allowed_routes(stub_app, claims) == {"operations.inspect", "operations.runs.read"}

    def should_let_a_role_made_of_every_permission_do_everything(self, stub_app):
        # An admin is a role like any other: whoever makes it puts every permission in it and calls it what they like.
        _configure("enforce")
        assert _allowed_routes(stub_app, _keycloak("x", {"boss": frozenset(PERMISSIONS)})) == set(POLICY.values())

    def should_let_a_role_of_the_settings_do_what_it_holds_and_nothing_else(self, stub_app):
        _configure("enforce", bundles={"planner": ["operations.inspect", "workflows.run"]})
        assert _allowed_routes(stub_app, _realm_role("planner")) == {"operations.inspect", "workflows.run"}

    def should_let_a_pattern_cover_a_whole_area_and_not_another(self, stub_app):
        _configure("enforce")
        assert _allowed_routes(stub_app, _realm_role("operations.*")) == {
            p for p in POLICY.values() if p.startswith("operations.")
        }

    def should_let_a_role_that_is_everything_do_everything(self, stub_app):
        _configure("enforce")
        assert _allowed_routes(stub_app, _realm_role("*")) == set(POLICY.values())

    def should_let_the_settings_say_what_a_role_holds_that_the_realm_makes_of_nothing(self, stub_app):
        _configure("enforce", bundles={"acex-admin": ["operations.inspect"], "acex-service": ["workers.*"]})
        assert _allowed_routes(stub_app, NAMES_ONLY) == {"operations.inspect", "workers.connect", "workers.report"}

    def should_add_what_two_roles_hold(self, stub_app):
        _configure("enforce", bundles={"planner": ["operations.inspect"], "runner": ["workflows.run"]})
        assert _allowed_routes(stub_app, _realm_role("planner", "runner")) == {"operations.inspect", "workflows.run"}

    def should_give_a_role_of_the_settings_nothing_in_the_other_group_of_routes(self, stub_app):
        # Reading a login in the clear is another permission, in the group of ACEX_AUTHZ_MODE.
        _configure("enforce", bundles={"planner": ["operations.inspect"]})
        assert "credentials.reveal" not in _allowed_routes(stub_app, _realm_role("planner"))

    def should_not_turn_a_role_of_the_settings_into_a_way_around_the_mode(self, stub_app):
        _configure("off", bundles={"planner": ["operations.inspect"]})
        assert _allowed_routes(stub_app, _realm_role("somebody-else")) == set(POLICY.values())


class TestSettings:
    def should_read_the_environment(self, monkeypatch):
        monkeypatch.setenv("ACEX_AUTHZ_OPERATIONS_MODE", "log")
        settings = Settings().authz
        assert (settings.mode, settings.operations_mode) == ("off", "log")

    def should_refuse_a_mode_it_does_not_know(self):
        with pytest.raises(ValueError):
            AuthorizationSettings(operations_mode="strict")


class TestDocumentation:
    @pytest.fixture
    def described(self, monkeypatch):
        monkeypatch.setattr(operation_runs, "NEDManager", MagicMock)
        _configure("off")
        return _app(MagicMock(), describe=True)

    def should_say_in_each_description_which_permission_a_route_needs(self, described):
        schema = described.openapi()["paths"]

        for (method, path), needed in POLICY.items():
            description = schema[path][method.lower()]["description"]
            assert "ACEX_AUTHZ_OPERATIONS_MODE" in description, (method, path)
            assert f"**Permission:** `{needed}`, to {PERMISSIONS[needed].summary}. Checked when" in description
            assert "acex-admin" not in description and "acex-service" not in description, (method, path)

    def should_say_which_permission_gives_more_on_the_routes_that_have_one_and_on_no_other(self, described):
        schema = described.openapi()["paths"]

        for method, path in POLICY:
            description = schema[path][method.lower()]["description"]
            has_one = "**Also:** `operations.jobs.all`, to " in description
            assert has_one == ((method, path) in WIDER_WITH), (method, path)

    def should_keep_what_a_route_already_said(self, described):
        description = described.openapi()["paths"][f"{API}/operations/execute"]["post"]["description"]
        assert description.startswith("Run raw commands on each node")

    def should_say_nothing_about_an_open_route(self, described):
        for method, path in OPEN:
            assert "**Permission:**" not in described.openapi()["paths"][path][method.lower()].get("description", "")

    def should_name_the_roles_of_the_settings_that_hold_it(self, monkeypatch):
        monkeypatch.setattr(operation_runs, "NEDManager", MagicMock)
        _configure("off", bundles={"robots": ["workers.*"], "night-shift": ["workers.connect"]})
        paths = _app(MagicMock(), describe=True).openapi()["paths"]
        connect = paths[f"{API}/workers/connect"]["post"]["description"]
        assert "The roles `night-shift`, `robots` of the settings hold it. Checked when" in connect
        assert "of the settings" not in paths[f"{API}/operations/execute"]["post"]["description"]


# The routes with a real database behind them: what a refusal leaves undone, and what a worker can still do.


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Producer:
    configured = True

    def publish(self, job_type: str, job_id: int) -> None:
        pass


class _Nodes:
    async def get(self, id: str):
        return SimpleNamespace(
            id=int(id), asset=SimpleNamespace(ned_id="Full"), logical_node=SimpleNamespace(hostname=f"sw-{id}")
        )


class _Neds:
    def get_driver_instance(self, name: str):
        return SimpleNamespace(capabilities=Capabilities(operations=["execute"], actions=["ping"]))


BROKER = RabbitMQSettings(host="rabbitmq", port=5672, vhost="acex", user="acex", password="s3cr/et")


@pytest.fixture
def stack(monkeypatch):
    """The routers over a real job manager, on a fresh database."""
    job_types = JobTypeRegistry()
    for job_type in registry:
        if job_type.name.startswith("acex.operations."):
            job_types.register(job_type)
    jobs = JobManager(_Db(), _Producer(), job_types)
    monkeypatch.setattr(operation_runs, "NEDManager", _Neds)
    engine = SimpleNamespace(
        jobs=jobs,
        inventory=SimpleNamespace(node_instances=_Nodes()),
        settings=SimpleNamespace(rabbitmq=BROKER),
        workflows=MagicMock(),
        workflow_runs=MagicMock(),
    )
    return SimpleNamespace(jobs=jobs, app=_app(engine))


EXECUTE = {"node_ids": [1, 2], "commands": ["show version"]}


class TestWithRealJobs:
    def should_leave_no_job_behind_when_a_token_without_the_permission_orders_a_command(self, stack):
        _configure("enforce")

        refused = _as(stack.app, NO_ROLES).post(f"{API}/operations/execute", json=EXECUTE)

        assert refused.status_code == 403
        assert stack.jobs.list_jobs(limit=10, offset=0).total == 0

    def should_order_a_command_for_a_token_that_holds_the_permission(self, stack):
        _configure("enforce")

        ordered = _as(stack.app, PERSON).post(f"{API}/operations/execute", json=EXECUTE)

        assert ordered.status_code == 202
        assert ordered.json()["created_by"] == "alice"
        assert stack.jobs.list_jobs(limit=10, offset=0).total == 1

    def should_not_let_the_worker_order_a_command_with_its_own_token(self, stack):
        _configure("enforce")
        assert _as(stack.app, WORKER).post(f"{API}/operations/execute", json=EXECUTE).status_code == 403

    def should_hand_the_broker_login_to_the_worker_only(self, stack):
        _configure("enforce")
        body = {"job_types": ["acex.operations.execute"]}

        refused = _as(stack.app, PERSON).post(f"{API}/workers/connect", json=body)
        assert refused.status_code == 403
        assert "s3cr/et" not in refused.text
        assert _as(stack.app, NO_ROLES).post(f"{API}/workers/connect", json=body).status_code == 403

        connected = _as(stack.app, WORKER).post(f"{API}/workers/connect", json=body)
        assert connected.status_code == 200
        assert connected.json()["broker"]["password"] == "s3cr/et"

    def should_let_the_worker_claim_and_report_a_job_and_nobody_else(self, stack):
        _configure("enforce")
        ordered = _as(stack.app, PERSON).post(f"{API}/operations/execute", json={**EXECUTE, "node_ids": [1]}).json()
        [job] = stack.jobs.children(ordered["id"])
        url = f"{API}/workers/jobs/{job.id}"

        for caller in (PERSON, NO_ROLES):
            assert _as(stack.app, caller).patch(url, json={"state": "running"}).status_code == 403
        assert stack.jobs.get(job.id).state == JobState.queued

        claimed = _as(stack.app, WORKER).patch(url, json={"state": "running"})
        assert claimed.status_code == 200
        assert claimed.json()["data"]["commands"] == ["show version"]
        done = _as(stack.app, WORKER).patch(url, json={"state": "succeeded", "result": {"responses": []}})
        assert done.status_code in (200, 422)

    def should_keep_jobs_from_a_token_that_cannot_purge_them(self, stack):
        _configure("enforce")
        _as(stack.app, PERSON).post(f"{API}/operations/execute", json=EXECUTE)

        assert _as(stack.app, WORKER).delete(f"{API}/workers/jobs").status_code == 403
        assert _as(stack.app, NO_ROLES).delete(f"{API}/workers/jobs/1").status_code == 403
        assert stack.jobs.list_jobs(limit=10, offset=0).total == 1

        # The run's batch and its two jobs.
        assert _as(stack.app, PERSON).delete(f"{API}/workers/jobs").json() == {"deleted": 3}

    def should_keep_the_output_of_a_run_from_a_token_without_the_permission(self, stack):
        _configure("enforce")
        run = _as(stack.app, PERSON).post(f"{API}/operations/execute", json=EXECUTE).json()

        for url in (f"{API}/operations/runs", f"{API}/operations/runs/{run['id']}", f"{API}/workers/jobs"):
            assert _as(stack.app, NO_ROLES).get(url).status_code == 403, url
            assert _as(stack.app, PERSON).get(url).status_code == 200, url
        csv = _as(stack.app, NO_ROLES).get(f"{API}/operations/runs/{run['id']}/report")
        assert csv.status_code == 403

    def should_log_and_go_on_in_log_mode(self, stack, caplog):
        _configure("log")
        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            ordered = _as(stack.app, NO_ROLES).post(f"{API}/operations/execute", json=EXECUTE)
        assert ordered.status_code == 202
        assert "Would be refused" in caplog.text


class TestJobsOfOtherPeople:
    """`operations.jobs` is for the jobs a person started; `operations.jobs.all` is for everyone's."""

    @pytest.fixture
    def runs(self, stack):
        """A run of alice's and a run of bob's, each a batch with two jobs under it, made with the checks off."""
        _configure("off")
        alice = _as(stack.app, PERSON).post(f"{API}/operations/execute", json=EXECUTE).json()["id"]
        bob = _as(stack.app, OWN_JOBS_ONLY).post(f"{API}/operations/execute", json=EXECUTE).json()["id"]
        return SimpleNamespace(alice=alice, bob=bob)

    def _list(self, stack, claims, **params):
        return _as(stack.app, claims).get(f"{API}/workers/jobs", params=params).json()

    def should_list_the_jobs_of_everyone_to_a_token_that_holds_the_permission(self, stack, runs):
        _configure("enforce")

        page = self._list(stack, PERSON)

        assert {job["id"] for job in page["items"]} == {runs.alice, runs.bob}
        assert page["sees_all"] is True
        assert {job["created_by"] for job in page["items"]} == {"alice", "bob"}

    def should_list_only_their_own_to_a_token_without_it(self, stack, runs):
        _configure("enforce")

        page = self._list(stack, OWN_JOBS_ONLY)

        assert [job["id"] for job in page["items"]] == [runs.bob]
        assert page["total"] == 1
        assert page["sees_all"] is False

    def should_not_let_a_token_without_it_ask_for_more(self, stack, runs):
        _configure("enforce")

        for params in ({"mine": False}, {"mine": True}, {"parent_id": runs.alice}, {"type": "acex.operations.execute"}):
            page = self._list(stack, OWN_JOBS_ONLY, **params)
            assert {job["created_by"] for job in page["items"]} <= {"bob"}, params

    def should_still_let_a_token_that_holds_it_narrow_the_list_to_its_own(self, stack, runs):
        _configure("enforce")

        page = self._list(stack, PERSON, mine=True)

        assert [job["id"] for job in page["items"]] == [runs.alice]
        assert page["sees_all"] is True

    def should_answer_404_for_the_job_of_somebody_else(self, stack, runs):
        _configure("enforce")
        bob = _as(stack.app, OWN_JOBS_ONLY)
        child = stack.jobs.children(runs.alice)[0].id

        assert bob.get(f"{API}/workers/jobs/{runs.alice}").status_code == 404
        assert bob.get(f"{API}/workers/jobs/{child}").status_code == 404
        assert bob.get(f"{API}/workers/jobs/{runs.bob}").status_code == 200
        assert _as(stack.app, PERSON).get(f"{API}/workers/jobs/{runs.bob}").status_code == 200

    def should_leave_the_job_of_somebody_else_as_it_is(self, stack, runs):
        _configure("enforce")
        bob = _as(stack.app, OWN_JOBS_ONLY)
        child = stack.jobs.children(runs.alice)[0].id

        for method, path in (
            ("POST", f"{runs.alice}/cancel"),
            ("POST", f"{child}/requeue"),
            ("DELETE", f"{runs.alice}"),
            ("DELETE", f"{child}"),
        ):
            assert bob.request(method, f"{API}/workers/jobs/{path}").status_code == 404, (method, path)

        assert stack.jobs.get(runs.alice) is not None
        assert stack.jobs.get(child).state == JobState.queued

    def should_let_a_token_without_it_stop_and_delete_its_own_job(self, stack, runs):
        _configure("enforce")
        bob = _as(stack.app, OWN_JOBS_ONLY)

        cancelled = bob.post(f"{API}/workers/jobs/{runs.bob}/cancel")
        assert cancelled.status_code == 200
        assert bob.delete(f"{API}/workers/jobs/{runs.bob}").status_code == 204
        assert stack.jobs.get(runs.bob) is None
        assert stack.jobs.get(runs.alice) is not None

    def should_let_a_token_that_holds_it_act_on_the_job_of_somebody_else(self, stack, runs):
        _configure("enforce")
        alice = _as(stack.app, PERSON)

        assert alice.post(f"{API}/workers/jobs/{runs.bob}/cancel").status_code == 200
        assert alice.delete(f"{API}/workers/jobs/{runs.bob}").status_code == 204

    def should_purge_only_its_own_jobs_for_a_token_without_it(self, stack, runs):
        _configure("enforce")

        purged = _as(stack.app, OWN_JOBS_ONLY).delete(f"{API}/workers/jobs")

        # Bob's batch and its two jobs.
        assert purged.json() == {"deleted": 3}
        assert stack.jobs.get(runs.alice) is not None
        assert stack.jobs.get(runs.bob) is None

    def should_purge_only_its_own_jobs_in_a_state_for_a_token_without_it(self, stack, runs):
        _configure("enforce")
        for run in (runs.alice, runs.bob):
            job = stack.jobs.children(run)[0].id
            url = f"{API}/workers/jobs/{job}"
            assert _as(stack.app, WORKER).patch(url, json={"state": "running"}).status_code == 200
            assert _as(stack.app, WORKER).patch(url, json={"state": "failed", "error": "x"}).status_code == 200

        purged = _as(stack.app, OWN_JOBS_ONLY).delete(f"{API}/workers/jobs", params={"state": "failed"})

        assert purged.json() == {"deleted": 1}
        assert any(job.state == JobState.failed for job in stack.jobs.children(runs.alice))
        assert len(stack.jobs.children(runs.bob)) == 1

    def should_purge_everyones_for_a_token_that_holds_it(self, stack, runs):
        _configure("enforce")
        assert _as(stack.app, PERSON).delete(f"{API}/workers/jobs").json() == {"deleted": 6}

    def should_show_everything_while_the_checks_are_off(self, stack, runs):
        _configure("off")

        page = self._list(stack, OWN_JOBS_ONLY)

        assert {job["id"] for job in page["items"]} == {runs.alice, runs.bob}
        assert page["sees_all"] is True

    def should_show_everything_and_log_who_would_see_less_in_log_mode(self, stack, runs, caplog):
        _configure("log")

        with caplog.at_level(logging.WARNING, logger="acex.auth"):
            page = self._list(stack, OWN_JOBS_ONLY)

        assert {job["id"] for job in page["items"]} == {runs.alice, runs.bob}
        assert page["sees_all"] is True
        assert "Would get less (GET /api/v1/workers/jobs)" in caplog.text
        assert "does not hold the permission operations.jobs.all" in caplog.text

    def should_still_refuse_a_token_without_operations_jobs(self, stack, runs):
        _configure("enforce")
        assert _as(stack.app, NO_ROLES).get(f"{API}/workers/jobs").status_code == 403

    def should_read_the_permission_from_a_role_of_the_settings_or_a_pattern(self, stack, runs):
        _configure(
            "enforce", bundles={"supervisor": ["operations.jobs", "operations.jobs.all"], "ops": ["operations.*"]}
        )

        for role in ("supervisor", "ops"):
            page = self._list(stack, _realm_role(role))
            assert page["sees_all"] is True, role
            assert {job["id"] for job in page["items"]} == {runs.alice, runs.bob}, role


class TestThroughTheApp:
    """The whole chain: settings, a signed token, the roles in it, and the application that puts the routes together."""

    @pytest.fixture
    def tokens(self, tmp_path, monkeypatch):
        from acex.automation_engine.automationengine import AutomationEngine
        from acex.database import Connection
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from jose import jwk, jwt

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("ACEX_CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        public = jwk.RSAKey(
            key.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode(),
            "RS256",
        ).to_dict()
        public["kid"] = "test"
        monkeypatch.setattr(auth, "_get_jwks", lambda force_refresh=False: {"keys": [public]})

        def token(**claims):
            body = {"iss": ISSUER, "aud": "acex", "sub": "someone", **claims}
            return {"Authorization": "Bearer " + jwt.encode(body, pem, algorithm="RS256", headers={"kid": "test"})}

        def build(operations_mode: str, bundles: dict | None = None):
            settings = Settings(
                oidc={"issuer_url": ISSUER},
                authz={"mode": "off", "operations_mode": operations_mode, "bundles": bundles or {}},
            )
            engine = AutomationEngine(db_connection=Connection(), settings=settings)
            app = engine.create_app()
            return app, TestClient(app, raise_server_exceptions=False)

        yield build, token
        auth.set_dev_mode(False)

    def should_refuse_a_signed_token_without_the_permission_on_every_route_that_runs_a_command(self, tokens):
        build, token = tokens
        _, client = build("enforce")
        plain = token()

        for method, path in (
            ("POST", "/operations/execute"),
            ("POST", "/operations/actions/ping"),
            ("POST", "/operations/patch/apply"),
            ("POST", "/operations/workflows/1/runs"),
            ("POST", "/workers/connect"),
            ("DELETE", "/workers/jobs"),
            ("GET", "/operations/runs/1"),
        ):
            assert client.request(method, API + path, json={}, headers=plain).status_code == 403, (method, path)
        assert client.request("POST", API + "/operations/execute", json={}).status_code == 401

    def should_let_a_token_of_a_role_made_of_permissions_through_to_the_handler(self, tokens):
        build, token = tokens
        _, client = build("enforce")
        person, worker = token(**PERSON), token(**WORKER)
        connect = {"job_types": ["acex.operations.execute"]}

        # Past the check each answers for itself: no broker is configured, and there is no such node.
        assert client.post(API + "/operations/execute", json=EXECUTE, headers=person).status_code in (404, 503)
        assert client.post(API + "/workers/connect", json=connect, headers=worker).status_code == 503
        assert client.post(API + "/workers/connect", json=connect, headers=person).status_code == 403
        assert client.post(API + "/operations/execute", json=EXECUTE, headers=worker).status_code == 403

    def should_refuse_a_signed_token_that_only_names_a_role(self, tokens):
        build, token = tokens
        _, client = build("enforce")
        named = token(**NAMES_ONLY)

        refused = client.post(API + "/operations/execute", json=EXECUTE, headers=named)
        assert (refused.status_code, refused.json()["detail"]) == (403, "Requires the permission operations.execute")
        connect = client.post(API + "/workers/connect", json={"job_types": ["acex.operations.execute"]}, headers=named)
        assert connect.status_code == 403

    def should_check_nothing_while_the_setting_is_off(self, tokens):
        build, token = tokens
        _, client = build("off")
        assert (
            client.post(
                API + "/workers/connect", json={"job_types": ["acex.operations.execute"]}, headers=token()
            ).status_code
            == 503
        )

    def should_give_a_signed_token_the_permissions_of_the_roles_of_the_settings(self, tokens):
        build, token = tokens
        _, client = build("enforce", {"planner": ["operations.inspect"]})
        planner = token(realm_access={"roles": ["planner"]})

        # Past the check each answers for itself: there is no such node, and no broker.
        assert client.post(API + "/operations/patch/render", json={}, headers=planner).status_code not in (401, 403)
        assert client.post(API + "/operations/execute", json=EXECUTE, headers=planner).status_code == 403
        composite = token(resource_access={"acex": {"roles": ["operations.execute"]}})
        assert client.post(API + "/operations/execute", json=EXECUTE, headers=composite).status_code in (404, 503)
        assert client.post(API + "/operations/patch/apply", json={}, headers=composite).status_code == 403

    def should_list_the_permissions_and_the_roles_for_any_valid_token(self, tokens):
        build, token = tokens
        _, client = build("log", {"planner": ["operations.inspect"]})

        assert client.get(API + "/auth/permissions").status_code == 401
        listed = client.get(API + "/auth/permissions", headers=token())
        assert listed.status_code == 200
        body = listed.json()
        assert {p["name"] for p in body["permissions"]} == set(PERMISSIONS)
        assert body["roles"] == {"planner": ["operations.inspect"]}
        assert body["modes"]["operations"] == {"setting": "ACEX_AUTHZ_OPERATIONS_MODE", "mode": "log"}

    def should_list_no_roles_for_an_installation_that_makes_them_in_its_identity_provider(self, tokens):
        build, token = tokens
        _, client = build("enforce")
        assert client.get(API + "/auth/permissions", headers=token()).json()["roles"] == {}

    def should_refuse_to_start_on_a_role_of_the_settings_with_a_permission_that_does_not_exist(self, tokens):
        build, _ = tokens
        with pytest.raises(ValueError, match="operations.exectue"):
            build("enforce", {"planner": ["operations.exectue"]})

    def should_describe_the_rules_in_the_applications_documentation(self, tokens, monkeypatch):
        build, _ = tokens
        monkeypatch.setattr(auth, "_get_discovery", lambda: None)
        app, _ = build("off")
        paths = app.openapi()["paths"]
        assert "ACEX_AUTHZ_OPERATIONS_MODE" in paths[f"{API}/operations/execute"]["post"]["description"]
        assert "ACEX_AUTHZ_MODE" in paths[f"{API}/inventory/credentials/{{id}}/secret"]["get"]["description"]
