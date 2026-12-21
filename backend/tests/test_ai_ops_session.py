from types import SimpleNamespace

import pytest
from acex.ai_ops.delegation import Delegation
from acex.api import auth
from acex.api.routers.ai_ops import create_router
from ai_ops_fakes import manager
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.mark.parametrize(
    ("token", "session_id", "expected"),
    [
        ("t", "web-1", {"Authorization": "Bearer t", "x-acex-session": "web-1"}),
        ("t", None, {"Authorization": "Bearer t"}),
        (None, "web-1", {"x-acex-session": "web-1"}),
        (None, None, {}),
    ],
)
def test_the_mcp_server_is_asked_as_the_caller(token, session_id, expected):
    client = manager(mcp_server_url="http://mcp.example/mcp")._mcp_client(token, session_id)
    assert client.transport.headers == expected


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/v1/ai_ops/ai/ask", {"prompt": "which nodes are there?"}),
        ("/api/v1/ai_ops/ai/config_analysis", {"task": "explain", "diff": "+vlan 10"}),
    ],
)
@pytest.mark.parametrize(("sent", "passed_on"), [("web-1", "web-1"), (None, None), ("not a session id", None)])
def test_the_session_of_the_request_goes_with_the_question(path, body, sent, passed_on):
    asked = {}

    async def answer(*args, **kwargs):
        asked.update(kwargs)
        yield "ok"

    ai = SimpleNamespace(ask=answer, analyze_config_diff=answer, delegation=Delegation(None))
    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(ai_ops_manager=ai)))
    app.dependency_overrides[auth.get_current_user] = lambda: {"sub": "alice"}
    with TestClient(app) as client:
        response = client.post(path, json=body, headers={"X-ACEX-Session": sent} if sent else {})

    assert response.status_code == 200
    assert asked["session_id"] == passed_on
