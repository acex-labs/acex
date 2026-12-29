"""AI settings: the organization context that the administrators write, and what every AI is told before its own prompt.
Mounted whether or not AI is configured, so that it can be written before."""

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.knowledge import Knowledge
from acex_devkit.models.ai_organization import AIGeneralPrompt, AIOrganizationContextResponse
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("ai.read"))
_WRITE = Depends(_auth.require_permission("ai.settings.write"))


class AIGeneralPromptRoute:
    def __init__(self, organization):
        self.organization = organization

    def get(self) -> AIGeneralPrompt:
        return AIGeneralPrompt(platform=Knowledge.platform(), organization=self.organization.text())


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/ai_settings", tags=["AI settings"])
    prompt = automation_engine.organization_context
    general = AIGeneralPromptRoute(prompt)
    router.add_api_route(
        "/organization_context",
        prompt.get,
        methods=["GET"],
        response_model=AIOrganizationContextResponse,
        dependencies=[_READ],
        summary="What every AI is told about the organization",
    )
    router.add_api_route(
        "/organization_context",
        prompt.set,
        methods=["PUT"],
        response_model=AIOrganizationContextResponse,
        dependencies=[_WRITE],
        summary="Write what every AI is told about the organization; empty for nothing",
    )
    router.add_api_route(
        "/general_prompt",
        general.get,
        methods=["GET"],
        response_model=AIGeneralPrompt,
        dependencies=[_READ],
        summary="What every AI is told before its own prompt: what ACE-X is, then the organization context",
    )
    return router
