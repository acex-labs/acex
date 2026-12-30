"""Tests for the AI agents resource via respx mocks."""

from __future__ import annotations

import json

import pytest
import respx
from acex_client.auth import NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.ai_agents import AIAgents
from acex_devkit.models.ai_agent import AIAgentCreate, AIAgentUpdate
from httpx import Response

API = "http://test/api/v1"

AGENT = {
    "id": 1,
    "name": "noc",
    "description": "",
    "enabled": True,
    "system_prompt": "You watch the network.",
    "revision": 1,
    "models": [{"provider": "azure", "model": "gpt-6.1", "reasoning_effort": None}],
    "max_rounds": None,
    "max_tokens": None,
    "max_seconds": None,
    "client_id": "acex-agent-noc",
    "verified_at": None,
    "verification_error": None,
}


@pytest.fixture
def agents():
    rest = RestClient(API, NullAuthProvider(), timeout=5.0)
    try:
        yield AIAgents(rest)
    finally:
        rest.close()


@respx.mock
def test_query_lists_the_agents(agents):
    respx.get(f"{API}/ai_agents").mock(return_value=Response(200, json=[AGENT]))
    [agent] = agents.query()
    assert (agent.name, agent.models[0].model) == ("noc", "gpt-6.1")


@respx.mock
def test_create_sends_the_secret_once(agents):
    route = respx.post(f"{API}/ai_agents").mock(return_value=Response(201, json=AGENT))
    agents.create(payload=AIAgentCreate(name="noc", client_id="acex-agent-noc", client_secret="s3cret"))
    assert json.loads(route.calls[0].request.content)["client_secret"] == "s3cret"


@respx.mock
def test_update_sends_only_the_fields_set(agents):
    route = respx.patch(f"{API}/ai_agents/1").mock(return_value=Response(200, json=AGENT))
    agents.update(id=1, payload=AIAgentUpdate(enabled=False))
    assert json.loads(route.calls[0].request.content) == {"enabled": False}


@respx.mock
def test_verify_returns_what_the_token_holds(agents):
    respx.post(f"{API}/ai_agents/1/verify").mock(
        return_value=Response(
            200,
            json={"ok": True, "verified_at": "2026-12-28T12:00:00Z", "azp": "acex-agent-noc", "roles": ["nodes.read"]},
        )
    )
    result = agents.verify(id=1)
    assert result.ok and result.roles == ["nodes.read"]
