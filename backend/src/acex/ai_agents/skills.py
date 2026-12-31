"""The skills of the AI: one library, kept in ACE-X, and whom each skill is assigned to.

A skill is assigned to agents, or to every AI (`all_ai`), which also covers the assistant and the analysis of a
configuration change. An AI is told each of its skills' name and description and loads the instructions with
`load_skill` (`acex_ai.skills.SkillTool`). Skills are written in ACE-X for now (`source` `local`); a `SKILL.md` of the
Agent Skills standard can be imported and exported, so a library also works in other harnesses.
"""

import builtins
from contextlib import contextmanager

import yaml
from acex.models.ai_agent import AIAgent
from acex.models.ai_skill import AISkill, AISkillAgent
from acex.models.authorship import dump_with_audit, touch
from acex_ai.skills import Skill
from acex_devkit.models.ai_skill import AISkillCreate, AISkillImport, AISkillResponse, AISkillUpdate
from pydantic import ValidationError
from sqlalchemy import or_
from sqlmodel import select


class AISkillNotFound(LookupError):
    pass


class AISkillConflict(ValueError):
    """Another skill has the name."""


class AISkillInvalid(ValueError):
    """The skill names an agent that does not exist, or a `SKILL.md` is not one."""


class SkillMarkdown:
    """A skill as a `SKILL.md`: YAML frontmatter with `name` and `description`, then the instructions."""

    FENCE = "---"

    @classmethod
    def parse(cls, markdown: str) -> AISkillUpdate:
        """The name, description and instructions of a `SKILL.md`. Other frontmatter (license, allowed-tools,
        metadata) is not kept."""
        lines = markdown.lstrip("﻿").splitlines()
        if not lines or lines[0].strip() != cls.FENCE:
            raise AISkillInvalid("A SKILL.md starts with frontmatter between --- lines, with name and description.")
        end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == cls.FENCE), None)
        if end is None:
            raise AISkillInvalid("The frontmatter of the SKILL.md is not closed with a --- line.")
        try:
            front = yaml.safe_load("\n".join(lines[1:end])) or {}
        except yaml.YAMLError as exc:
            raise AISkillInvalid(f"The frontmatter of the SKILL.md is not YAML: {exc}") from exc
        if not isinstance(front, dict) or not front.get("name") or not front.get("description"):
            raise AISkillInvalid("The frontmatter of the SKILL.md needs a name and a description.")
        try:
            return AISkillUpdate(
                name=str(front["name"]),
                description=str(front["description"]).strip(),
                instructions="\n".join(lines[end + 1 :]).strip("\n"),
            )
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise AISkillInvalid(f"The SKILL.md does not make a skill: {problems}") from exc

    @classmethod
    def render(cls, skill: AISkillResponse) -> str:
        front = yaml.safe_dump(
            {"name": skill.name, "description": skill.description}, sort_keys=False, allow_unicode=True, width=1000
        )
        return f"{cls.FENCE}\n{front}{cls.FENCE}\n\n{skill.instructions.strip()}\n"


class AISkillManager:
    def __init__(self, db):
        self.db = db

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def list(self, agent_id: int | None = None) -> builtins.list[AISkillResponse]:
        """Every skill, by name; with `agent_id`, the skills that agent has (its own and those of every AI)."""
        with self.session() as session:
            rows = session.exec(self.query(agent_id).order_by(AISkill.name)).all()
            agents = self.agents(session, [row.id for row in rows])
            return [self.response(row, agents[row.id]) for row in rows]

    def get(self, id: int) -> AISkillResponse:
        with self.session() as session:
            return self.full_response(session, self.row(session, id))

    def create(self, payload: AISkillCreate) -> AISkillResponse:
        with self.session() as session:
            self.check_free(session, payload.name)
            self.check_agents(session, payload.agent_ids)
            row = AISkill(**payload.model_dump(exclude={"agent_ids"}))
            session.add(row)
            session.flush()
            self.keep_agents(session, row.id, payload.agent_ids)
            session.commit()
            session.refresh(row)
            return self.full_response(session, row)

    def update(self, id: int, payload: AISkillUpdate) -> AISkillResponse:
        changes = {key: value for key, value in payload.model_dump(exclude_unset=True).items() if value is not None}
        agent_ids = changes.pop("agent_ids", None)
        with self.session() as session:
            row = self.row(session, id)
            self.check_free(session, changes.get("name", row.name), but=id)
            if agent_ids is not None:
                self.check_agents(session, agent_ids)
            if any(key in changes and changes[key] != getattr(row, key) for key in ("description", "instructions")):
                row.revision += 1
            for key, value in changes.items():
                setattr(row, key, value)
            if agent_ids is not None and sorted(set(agent_ids)) != self.agents(session, [id])[id]:
                self.keep_agents(session, id, agent_ids)
                touch(session, row)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.full_response(session, row)

    def delete(self, id: int) -> None:
        with self.session() as session:
            row = self.row(session, id)
            self.keep_agents(session, id, [])
            session.delete(row)
            session.commit()

    def import_markdown(self, payload: AISkillImport) -> tuple[AISkillResponse, bool]:
        """Add the skill of a `SKILL.md`, or give a skill of the same name its description and instructions. Gives
        the skill and whether it is new."""
        parsed = SkillMarkdown.parse(payload.markdown)
        with self.session() as session:
            existing = session.exec(select(AISkill.id).where(AISkill.name == parsed.name)).first()
        if existing is None:
            return self.create(AISkillCreate(**parsed.model_dump(exclude_none=True))), True
        return self.update(existing, parsed), False

    def markdown(self, id: int) -> tuple[str, str]:
        """The skill as a `SKILL.md`, and its name."""
        skill = self.get(id)
        return SkillMarkdown.render(skill), skill.name

    def for_agent(self, agent_id: int) -> builtins.list[Skill]:
        """The skills an agent has now: its own and those of every AI."""
        return self.skills(agent_id)

    def for_all_ai(self) -> builtins.list[Skill]:
        """The skills every AI has, which is all the assistant and the analysis have."""
        return self.skills(None, only_all_ai=True)

    def skills(self, agent_id: int | None, only_all_ai: bool = False) -> builtins.list[Skill]:
        query = select(AISkill).where(AISkill.all_ai) if only_all_ai else self.query(agent_id)
        with self.session() as session:
            rows = session.exec(query.order_by(AISkill.name)).all()
            return [Skill(row.name, row.description, row.instructions) for row in rows]

    @staticmethod
    def query(agent_id: int | None):
        if agent_id is None:
            return select(AISkill)
        assigned = select(AISkillAgent.skill_id).where(AISkillAgent.agent_id == agent_id)
        return select(AISkill).where(or_(AISkill.all_ai, AISkill.id.in_(assigned)))

    @staticmethod
    def agents(session, ids: builtins.list[int]) -> dict[int, builtins.list[int]]:
        """The agents each of the skills `ids` is assigned to."""
        found: dict[int, builtins.list[int]] = {id: [] for id in ids}
        query = (
            select(AISkillAgent)
            .where(AISkillAgent.skill_id.in_(ids))
            .order_by(AISkillAgent.skill_id, AISkillAgent.agent_id)
        )
        for row in session.exec(query).all():
            found[row.skill_id].append(row.agent_id)
        return found

    @staticmethod
    def keep_agents(session, id: int, agent_ids: builtins.list[int]) -> None:
        """Make `agent_ids` the agents the skill `id` is assigned to."""
        for row in session.exec(select(AISkillAgent).where(AISkillAgent.skill_id == id)).all():
            session.delete(row)
        session.flush()
        for agent_id in sorted(set(agent_ids)):
            session.add(AISkillAgent(skill_id=id, agent_id=agent_id))

    @staticmethod
    def check_agents(session, agent_ids: builtins.list[int]) -> None:
        ids = set(agent_ids)
        if not ids:
            return
        missing = sorted(ids - set(session.exec(select(AIAgent.id).where(AIAgent.id.in_(ids))).all()))
        if missing:
            raise AISkillInvalid(f"No AI agent with id {', '.join(map(str, missing))}.")

    @staticmethod
    def check_free(session, name: str, but: int | None = None) -> None:
        other = session.exec(select(AISkill).where(AISkill.name == name)).first()
        if other is not None and other.id != but:
            raise AISkillConflict(f"There is already a skill named {name!r}.")

    @staticmethod
    def row(session, id: int) -> AISkill:
        row = session.get(AISkill, id)
        if row is None:
            raise AISkillNotFound(f"No skill with id {id}.")
        return row

    def full_response(self, session, row: AISkill) -> AISkillResponse:
        return self.response(row, self.agents(session, [row.id])[row.id])

    @staticmethod
    def response(row: AISkill, agent_ids: builtins.list[int]) -> AISkillResponse:
        return AISkillResponse.model_validate({**dump_with_audit(row), "agent_ids": agent_ids})


__all__ = ["AISkillConflict", "AISkillInvalid", "AISkillManager", "AISkillNotFound", "SkillMarkdown"]
