"""Skills of the AI — `client.ai_skills`."""

import json

import pytest
import respx
from acex_client.auth import NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.ai_skills import AISkills
from acex_devkit.models.ai_skill import AISkillImport, AISkillUpdate
from httpx import Response

API = "http://test/api/v1"

SKILL = {
    "id": 1,
    "name": "uplink-check",
    "description": "How to check uplinks.",
    "instructions": "1. List the nodes.",
    "all_ai": False,
    "agent_ids": [3],
    "source": "local",
    "revision": 1,
}


@pytest.fixture
def skills():
    return AISkills(RestClient(API, NullAuthProvider()))


@respx.mock
def test_query_lists_the_skills_of_an_agent(skills):
    route = respx.get(f"{API}/ai_skills").mock(return_value=Response(200, json=[SKILL]))
    [skill] = skills.query(agent_id=3)
    assert skill.agent_ids == [3] and route.calls[0].request.url.params["agent_id"] == "3"


@respx.mock
def test_update_replaces_whom_it_is_assigned_to(skills):
    route = respx.patch(f"{API}/ai_skills/1").mock(return_value=Response(200, json=SKILL))
    skills.update(id=1, payload=AISkillUpdate(agent_ids=[3, 4]))
    assert json.loads(route.calls[0].request.content) == {"agent_ids": [3, 4]}


@respx.mock
def test_import_and_export_a_skill_md(skills):
    respx.post(f"{API}/ai_skills/import").mock(return_value=Response(201, json=SKILL))
    respx.get(f"{API}/ai_skills/1/skill.md").mock(return_value=Response(200, text="---\nname: uplink-check\n---\n"))
    assert skills.import_markdown(payload=AISkillImport(markdown="---\n")).name == "uplink-check"
    assert skills.export_markdown(1).startswith("---\nname: uplink-check")
