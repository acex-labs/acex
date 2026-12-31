"""The skills of the AI: the library, whom each skill is assigned to, and SKILL.md import and export."""

import builtins

from acex.ai_agents.skills import AISkillConflict, AISkillInvalid, AISkillNotFound
from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.models.ai_skill import AISkillCreate, AISkillImport, AISkillResponse, AISkillUpdate
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

_READ = Depends(_auth.require_permission("ai.agents.read"))
_WRITE = Depends(_auth.require_permission("ai.agents.write"))


class AISkillRoutes:
    """The routes over the skills, each answering the manager's refusals with their status."""

    STATUS = {
        AISkillNotFound: status.HTTP_404_NOT_FOUND,
        AISkillConflict: status.HTTP_409_CONFLICT,
        AISkillInvalid: status.HTTP_422_UNPROCESSABLE_CONTENT,
    }

    def __init__(self, skills):
        self.skills = skills

    def list(
        self, agent_id: int | None = Query(None, description="Only the skills this agent has.")
    ) -> builtins.list[AISkillResponse]:
        """Every skill, by name; with `agent_id`, those the agent has: its own and those of every AI."""
        return self.skills.list(agent_id)

    def get(self, id: int) -> AISkillResponse:
        return self.answer(self.skills.get, id)

    def create(self, payload: AISkillCreate) -> AISkillResponse:
        return self.answer(self.skills.create, payload)

    def update(self, id: int, payload: AISkillUpdate) -> AISkillResponse:
        """Change a skill. `agent_ids` replaces the agents it is assigned to."""
        return self.answer(self.skills.update, id, payload)

    def delete(self, id: int) -> None:
        self.answer(self.skills.delete, id)

    def import_markdown(self, payload: AISkillImport, response: Response) -> AISkillResponse:
        """Add the skill of a `SKILL.md`, or update the skill of the same name (201 when it is new). Whom it is
        assigned to stays as it was."""
        skill, created = self.answer(self.skills.import_markdown, payload)
        response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return skill

    def export_markdown(self, id: int) -> Response:
        """The skill as a `SKILL.md`."""
        text, name = self.answer(self.skills.markdown, id)
        headers = {"Content-Disposition": f'attachment; filename="{name}.SKILL.md"'}
        return Response(text, media_type="text/markdown; charset=utf-8", headers=headers)

    def answer(self, call, *args):
        try:
            return call(*args)
        except tuple(self.STATUS) as exc:
            raise HTTPException(status_code=self.STATUS[type(exc)], detail=str(exc)) from exc


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/ai_skills", tags=["AI skills"])
    routes = AISkillRoutes(automation_engine.ai_skills)
    router.add_api_route("", routes.list, methods=["GET"], response_model=list[AISkillResponse], dependencies=[_READ])
    router.add_api_route(
        "",
        routes.create,
        methods=["POST"],
        response_model=AISkillResponse,
        status_code=status.HTTP_201_CREATED,
        dependencies=[_WRITE],
    )
    router.add_api_route(
        "/import", routes.import_markdown, methods=["POST"], response_model=AISkillResponse, dependencies=[_WRITE]
    )
    router.add_api_route("/{id}", routes.get, methods=["GET"], response_model=AISkillResponse, dependencies=[_READ])
    router.add_api_route(
        "/{id}", routes.update, methods=["PATCH"], response_model=AISkillResponse, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/{id}", routes.delete, methods=["DELETE"], status_code=status.HTTP_204_NO_CONTENT, dependencies=[_WRITE]
    )
    router.add_api_route(
        "/{id}/skill.md",
        routes.export_markdown,
        methods=["GET"],
        response_class=Response,
        responses={200: {"content": {"text/markdown": {}}}},
        dependencies=[_READ],
    )
    return router
