"""The logins telemetry uses are handed out in two places: a telemetry agent's config asked for with its secrets, and
the Grafana datasource. Both need the permission `observability.secrets.reveal`; the masked config stays open."""

from unittest.mock import MagicMock

import pytest
from acex.api import auth
from acex.api.routers import observability, observability_agents
from fastapi import FastAPI
from fastapi.testclient import TestClient

ISSUER = "https://keycloak.example/realms/acex"
KEYCLOAK_CLAIMS = ("realm_access.roles", "resource_access.{audience}.roles")
API = "/api/v1/observability"
CONFIG = f"{API}/agents/1/config"
DATASOURCE = f"{API}/grafana/datasources/acex-influxdb-0"

HOLDER = {"sub": "svc", "resource_access": {"acex": {"roles": ["observability.read", "observability.secrets.reveal"]}}}
#: Reading device logins and metrics is not reading the logins telemetry uses.
OTHERS = {
    "sub": "bob",
    "resource_access": {"acex": {"roles": ["observability.read", "credentials.reveal", "observability.metrics.read"]}},
}
#: Reading telemetry, without its logins.
READER = {"sub": "alice", "resource_access": {"acex": {"roles": ["observability.read"]}}}
NO_ROLES = {"sub": "alice"}


@pytest.fixture(autouse=True)
def _reset_auth():
    yield
    auth.configure(None)
    auth.configure_authorization("off", KEYCLOAK_CLAIMS)


def _engine() -> MagicMock:
    engine = MagicMock()
    telemetry = engine.inventory.telemetry_agent_manager
    grafana = engine.inventory.grafana_renderer

    def get_config(id: int, reveal_secrets: bool = False) -> str:
        return "clear" if reveal_secrets else "masked"

    def get_datasource(uid: str) -> dict:
        return {"uid": uid}

    def answer_nothing() -> list:
        return []

    telemetry.get_config = get_config
    grafana.get_datasource = get_datasource
    grafana.list_datasources = answer_nothing
    for name in ("create", "query", "get", "update", "delete", "set_nodes", "add_node", "remove_node", "add_rule"):
        setattr(telemetry, name, answer_nothing)
    telemetry.remove_rule = telemetry.ack = grafana.list_dashboards = grafana.get_dashboard = answer_nothing
    return engine


def _client(mode: str, claims: dict) -> TestClient:
    auth.configure(ISSUER, "acex")
    auth.configure_authorization(mode, KEYCLOAK_CLAIMS)
    engine = _engine()
    app = FastAPI()
    for module in (observability, observability_agents):
        router = module.create_router(engine)
        auth.describe_permission_rules(router)
        app.include_router(router)
    app.dependency_overrides[auth.get_current_user] = lambda: claims
    return TestClient(app)


class TestEnforce:
    @pytest.mark.parametrize("claims", [READER, OTHERS])
    @pytest.mark.parametrize("flag", ["true", "True", "1", "yes", "on"])
    def should_refuse_the_config_with_its_secrets(self, claims, flag):
        response = _client("enforce", claims).get(CONFIG, params={"reveal_secrets": flag})
        assert response.status_code == 403
        assert response.json()["detail"] == "Requires the permission observability.secrets.reveal"

    def should_refuse_it_when_the_parameter_is_repeated_to_end_in_true(self):
        response = _client("enforce", READER).get(f"{CONFIG}?reveal_secrets=false&reveal_secrets=true")
        assert response.status_code == 403

    @pytest.mark.parametrize("claims", [NO_ROLES, OTHERS])
    def should_refuse_the_grafana_datasource(self, claims):
        assert _client("enforce", claims).get(DATASOURCE).status_code == 403

    @pytest.mark.parametrize("params", [{}, {"reveal_secrets": "false"}])
    def should_give_the_masked_config_to_an_account_that_reads_telemetry(self, params):
        response = _client("enforce", READER).get(CONFIG, params=params)
        assert (response.status_code, response.text) == (200, "masked")

    def should_list_the_datasources_to_an_account_that_reads_telemetry(self):
        assert _client("enforce", READER).get(f"{API}/grafana/datasources").status_code == 200

    def should_give_an_account_that_does_not_read_telemetry_neither(self):
        client = _client("enforce", NO_ROLES)
        assert client.get(CONFIG).json()["detail"] == "Requires the permission observability.read"
        assert client.get(f"{API}/grafana/datasources").status_code == 403

    def should_give_both_to_an_account_with_the_permission(self):
        client = _client("enforce", HOLDER)
        response = client.get(CONFIG, params={"reveal_secrets": "true"})
        assert (response.status_code, response.text) == (200, "clear")
        assert client.get(DATASOURCE).status_code == 200


class TestNotEnforced:
    @pytest.mark.parametrize("mode", ["off", "log"])
    def should_let_every_account_through(self, mode):
        client = _client(mode, NO_ROLES)
        assert client.get(CONFIG, params={"reveal_secrets": "true"}).text == "clear"
        assert client.get(DATASOURCE).status_code == 200


class TestDescription:
    def should_say_that_only_the_secrets_of_a_config_need_the_permission(self):
        paths = _client("enforce", NO_ROLES).get("/openapi.json").json()["paths"]
        config = paths[f"{API}/agents/{{id}}/config"]["get"]
        assert "**Permission with `reveal_secrets=true`:** `observability.secrets.reveal`" in config["description"]
        assert [p["name"] for p in config["parameters"]].count("reveal_secrets") == 1
