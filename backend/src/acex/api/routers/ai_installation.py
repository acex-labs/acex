"""AI settings: the installation prompt that the administrators write, and what every AI is told before its own prompt.
Mounted whether or not AI is configured, so that it can be written before."""

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.knowledge import Knowledge
from acex_devkit.models.ai_installation import AIGeneralPrompt, AIInstallationPromptResponse
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("ai.read"))
_WRITE = Depends(_auth.require_permission("ai.settings.write"))


class AIGeneralPromptRoute:
    def __init__(self, installation):
        self.installation = installation

    def get(self) -> AIGeneralPrompt:
        return AIGeneralPrompt(platform=Knowledge.platform(), installation=self.installation.text())


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/ai_settings", tags=["AI settings"])
    prompt = automation_engine.installation_prompt
    general = AIGeneralPromptRoute(prompt)
    router.add_api_route(
        "/installation_prompt",
        prompt.get,
        methods=["GET"],
        response_model=AIInstallationPromptResponse,
        dependencies=[_READ],
        summary="What every AI is told about this installation",
    )
    router.add_api_route(
        "/installation_prompt",
        prompt.set,
        methods=["PUT"],
        response_model=AIInstallationPromptResponse,
        dependencies=[_WRITE],
        summary="Write what every AI is told about this installation; empty for nothing",
    )
    router.add_api_route(
        "/general_prompt",
        general.get,
        methods=["GET"],
        response_model=AIGeneralPrompt,
        dependencies=[_READ],
        summary="What every AI is told before its own prompt: what ACE-X is, then the installation prompt",
    )
    return router
