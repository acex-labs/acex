"""Models of the AI — `client.ai_chains`."""

import json

import pytest
import respx
from acex_client.auth import NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.ai_chains import AIChains
from acex_devkit.models.ai_chain import AIChainUpdate
from acex_devkit.models.ai_ops import AiChainLevel
from httpx import Response

API = "http://test/api/v1"

ESSITY = {"provider": "essity", "model": "gpt-6.1-sol"}
BERGET = {"provider": "berget", "model": "zai-org/GLM-5.2"}
CHAT = {
    "task": "chat",
    "levels": [ESSITY, BERGET],
    "default": [ESSITY],
    "override": [ESSITY, BERGET],
    "unavailable": [],
}


@pytest.fixture
def chains():
    return AIChains(RestClient(API, NullAuthProvider()))


@respx.mock
def test_query_gives_each_task_its_chain_default_and_override(chains):
    respx.get(f"{API}/ai_settings/chains").mock(return_value=Response(200, json=[CHAT]))
    [chat] = chains.query()
    assert chat.task == "chat" and chat.default == [AiChainLevel(**ESSITY)] and len(chat.levels) == 2


@respx.mock
def test_set_sends_the_levels_in_order(chains):
    route = respx.put(f"{API}/ai_settings/chains/chat").mock(return_value=Response(200, json=CHAT))
    chains.set(task="chat", payload=AIChainUpdate(levels=[AiChainLevel(**ESSITY), AiChainLevel(**BERGET)]))
    assert json.loads(route.calls[0].request.content) == {"levels": [ESSITY, BERGET]}


@respx.mock
def test_reset_goes_back_to_the_default(chains):
    reset = {**CHAT, "levels": [ESSITY], "override": None}
    respx.delete(f"{API}/ai_settings/chains/chat").mock(return_value=Response(200, json=reset))
    assert chains.reset(task="chat").override is None
