"""Skills of the AI: one library in ACE-X, each skill assigned to agents or to every AI, imported and exported as the
SKILL.md of the Agent Skills standard. An AI is told each skill's name and description and loads its instructions
with `load_skill`."""

import asyncio
from types import SimpleNamespace

import pytest
from acex.ai_agents.skills import AISkillConflict, AISkillInvalid, AISkillManager, AISkillNotFound, SkillMarkdown
from acex.ai_ops.prompts import Prompts
from acex.api import auth
from acex.api.routers import ai_skills as ai_skills_router
from acex.models.ai_agent import AIAgent
from acex_ai.skills import Skill, SkillTool
from acex_ai.types import TextDelta, ToolCall
from acex_devkit.models.ai_skill import AISkillCreate, AISkillImport, AISkillUpdate
from ai_ops_fakes import FakeAdapter, manager
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

SKILL_MD = """---
name: uplink-check
description: How to check the uplinks of a site. Use it when asked about uplinks.
license: MIT
---

# Uplink check

1. List the site's nodes.
"""


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


class _Lab:
    def __init__(self):
        self.db = _Db()
        self.skills = AISkillManager(self.db)

    def agent(self, name: str) -> int:
        with Session(self.db.engine) as session:
            row = AIAgent(name=name, client_id=f"acex-agent-{name}")
            session.add(row)
            session.commit()
            return row.id

    def skill(self, name: str = "uplink-check", **fields) -> int:
        body = {"description": f"How to do {name}.", "instructions": f"Do {name} well.", **fields}
        return self.skills.create(AISkillCreate(name=name, **body)).id


@pytest.fixture
def lab():
    return _Lab()


class TestTheLibrary:
    def should_keep_a_skill_and_whom_it_is_assigned_to(self, lab):
        noc, analyst = lab.agent("noc"), lab.agent("analyst")
        skill = lab.skills.get(lab.skill(agent_ids=[analyst, noc, noc]))
        assert (skill.name, skill.source, skill.revision, skill.agent_ids) == (
            "uplink-check",
            "local",
            1,
            [noc, analyst],
        )

    def should_give_an_agent_its_own_skills_and_those_of_every_ai(self, lab):
        noc, analyst = lab.agent("noc"), lab.agent("analyst")
        lab.skill("uplink-check", agent_ids=[noc])
        lab.skill("naming", all_ai=True)
        lab.skill("cve-triage", agent_ids=[analyst])
        assert [s.name for s in lab.skills.list(noc)] == ["naming", "uplink-check"]
        assert [s.name for s in lab.skills.for_agent(noc)] == ["naming", "uplink-check"]
        assert [s.name for s in lab.skills.for_all_ai()] == ["naming"]
        assert [s.name for s in lab.skills.list()] == ["cve-triage", "naming", "uplink-check"]

    def should_count_a_revision_only_when_what_the_ai_reads_changes(self, lab):
        noc = lab.agent("noc")
        id = lab.skill()
        assert lab.skills.update(id, AISkillUpdate(agent_ids=[noc], all_ai=True)).revision == 1
        updated = lab.skills.update(id, AISkillUpdate(instructions="Do it better."))
        assert (updated.revision, updated.agent_ids, updated.all_ai) == (2, [noc], True)
        assert lab.skills.update(id, AISkillUpdate(agent_ids=[])).agent_ids == []

    def should_refuse_a_name_taken_or_an_agent_that_does_not_exist(self, lab):
        lab.skill()
        with pytest.raises(AISkillConflict, match="already a skill named 'uplink-check'"):
            lab.skill()
        with pytest.raises(AISkillInvalid, match="id 99"):
            lab.skill("other", agent_ids=[99])
        with pytest.raises(AISkillNotFound):
            lab.skills.get(42)

    def should_take_only_names_of_the_agent_skills_standard(self):
        for name in ("Uplink", "uplink_check", "-uplink", "uplink--check", "x" * 65):
            with pytest.raises(ValidationError):
                AISkillCreate(name=name, description="d")

    def should_delete_a_skill_and_its_assignments(self, lab):
        id = lab.skill(agent_ids=[lab.agent("noc")])
        lab.skills.delete(id)
        with pytest.raises(AISkillNotFound):
            lab.skills.get(id)


class TestSkillMd:
    def should_import_a_skill_md_and_keep_its_name_description_and_instructions(self, lab):
        skill, created = lab.skills.import_markdown(AISkillImport(markdown=SKILL_MD))
        assert created and skill.name == "uplink-check"
        assert skill.description == "How to check the uplinks of a site. Use it when asked about uplinks."
        assert skill.instructions == "# Uplink check\n\n1. List the site's nodes."

    def should_update_a_skill_of_the_same_name_and_keep_whom_it_is_assigned_to(self, lab):
        noc = lab.agent("noc")
        lab.skill(agent_ids=[noc])
        skill, created = lab.skills.import_markdown(AISkillImport(markdown=SKILL_MD))
        assert not created and skill.agent_ids == [noc] and skill.revision == 2

    def should_export_what_imports_again(self, lab):
        skill, _ = lab.skills.import_markdown(AISkillImport(markdown=SKILL_MD))
        text, name = lab.skills.markdown(skill.id)
        assert name == "uplink-check" and text.startswith("---\nname: uplink-check\ndescription: How to check")
        again = SkillMarkdown.parse(text)
        assert (again.name, again.description, again.instructions) == (
            skill.name,
            skill.description,
            skill.instructions,
        )

    @pytest.mark.parametrize(
        ("markdown", "reason"),
        [
            ("# Just markdown", "starts with frontmatter"),
            ("---\nname: x\n", "not closed"),
            ("---\nname: [x\n---\n", "not YAML"),
            ("---\nname: x\n---\n", "needs a name and a description"),
            ("---\nname: Not A Name\ndescription: d\n---\n", "does not make a skill: name"),
        ],
    )
    def should_refuse_what_is_not_a_skill_md(self, markdown, reason):
        with pytest.raises(AISkillInvalid, match=reason):
            SkillMarkdown.parse(markdown)


class TestTheCatalog:
    def should_come_after_the_task_prompt(self):
        catalog = SkillTool([Skill("uplink-check", "How to check uplinks.", "1. List the nodes.")]).catalog()
        prompts = Prompts().agent("You watch the network.", catalog)
        assert prompts.index(catalog) == prompts.index("You watch the network.") + 1
        assert Prompts().chat(catalog)[-1] == catalog and Prompts().analysis(catalog)[-1] == catalog
        assert Prompts().chat(None) == Prompts().chat()


class TestTheApi:
    @pytest.fixture
    def client(self, lab):
        app = FastAPI()
        app.include_router(ai_skills_router.create_router(SimpleNamespace(ai_skills=lab.skills)))
        app.dependency_overrides[auth.get_current_user] = lambda: {"preferred_username": "alice"}
        return TestClient(app)

    def should_create_assign_and_list_by_agent(self, client, lab):
        noc = lab.agent("noc")
        body = {"name": "uplink-check", "description": "How to check uplinks.", "agent_ids": [noc]}
        created = client.post("/api/v1/ai_skills", json=body)
        assert created.status_code == 201
        assert [s["name"] for s in client.get("/api/v1/ai_skills", params={"agent_id": noc}).json()] == ["uplink-check"]
        assert client.get("/api/v1/ai_skills", params={"agent_id": noc + 1}).json() == []

    def should_import_and_export_a_skill_md(self, client):
        imported = client.post("/api/v1/ai_skills/import", json={"markdown": SKILL_MD})
        assert imported.status_code == 201
        again = client.post("/api/v1/ai_skills/import", json={"markdown": SKILL_MD})
        assert again.status_code == 200 and again.json()["id"] == imported.json()["id"]
        exported = client.get(f"/api/v1/ai_skills/{imported.json()['id']}/skill.md")
        assert exported.headers["content-type"].startswith("text/markdown")
        assert 'filename="uplink-check.SKILL.md"' in exported.headers["content-disposition"]
        assert exported.text.startswith("---\nname: uplink-check")

    def should_answer_a_refusal_with_its_status_and_reason(self, client):
        body = {"name": "uplink-check", "description": "d"}
        client.post("/api/v1/ai_skills", json=body)
        assert client.post("/api/v1/ai_skills", json=body).status_code == 409
        assert client.post("/api/v1/ai_skills/import", json={"markdown": "# no"}).status_code == 422
        assert client.patch("/api/v1/ai_skills/99", json={"all_ai": True}).status_code == 404


class TestTheAssistant:
    @staticmethod
    async def collect(stream) -> list:
        return [item async for item in stream]

    def should_have_the_skills_of_every_ai_and_load_them(self):
        call = ToolCall("c1", "load_skill", {"name": "naming"}, '{"name": "naming"}')
        p1 = FakeAdapter([call], [TextDelta("Done.")])
        ai = manager(p1=p1)
        ai.skills = lambda: [Skill("naming", "How nodes are named.", "Sites first, then roles.")]

        asyncio.run(self.collect(ai.ask("What is sto1-core1?")))
        first, second = p1.turns
        assert "load_skill" in [tool.name for tool in first.tools]
        assert any("- naming: How nodes are named." in getattr(item, "text", "") for item in first.conversation)
        assert "Sites first, then roles." in second.conversation[-1].output
