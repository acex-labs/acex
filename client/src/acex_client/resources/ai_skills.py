"""Skills of the AI — `/ai_skills/*`: one library of SKILL.md skills, and the agents each is assigned to."""

from __future__ import annotations

from acex_devkit.models.ai_skill import AISkillCreate, AISkillImport, AISkillResponse, AISkillUpdate

from acex_client.resources.base import ActionMixin, Resource, action


class AISkills(Resource, ActionMixin):
    """Skills of the AI — `/ai_skills`. A skill is assigned to agents (`agent_ids`) or to every AI (`all_ai`)."""

    path = "/ai_skills"

    @action("GET", "")
    def query(self, agent_id: int | None = None) -> list[AISkillResponse]:
        """Every skill; with agent_id, those the agent has (its own and those of every AI)."""

    @action("GET", "{id}")
    def get(self, id: int) -> AISkillResponse: ...

    @action("POST", "")
    def create(self, payload: AISkillCreate) -> AISkillResponse:
        """A name another skill has raises AcexConflictError."""

    @action("PATCH", "{id}")
    def update(self, id: int, payload: AISkillUpdate) -> AISkillResponse:
        """Change the fields sent; agent_ids replaces whom it is assigned to."""

    @action("DELETE", "{id}")
    def delete(self, id: int) -> None: ...

    @action("POST", "import")
    def import_markdown(self, payload: AISkillImport) -> AISkillResponse:
        """Add the skill of a SKILL.md, or update the skill of the same name."""

    def export_markdown(self, id: int) -> str:
        """The skill as a SKILL.md."""
        return self.rest.download(f"{self.path}/{id}/skill.md").decode()
