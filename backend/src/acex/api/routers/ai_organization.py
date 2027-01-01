"""AI settings: the organization context that the administrators write, what every AI is told before its own prompt,
and the models of the assistant and the analysis. Mounted whether or not AI is configured, so that it can be written
before."""

from acex.ai_ops.chains import AIChainInvalid
from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex_devkit.knowledge import Knowledge
from acex_devkit.models.ai_chain import AIChainResponse, AIChainTask, AIChainUpdate
from acex_devkit.models.ai_organization import AIGeneralPrompt, AIOrganizationContextResponse
from fastapi import APIRouter, Depends, HTTPException, status

_READ = Depends(_auth.require_permission("ai.read"))
_WRITE = Depends(_auth.require_permission("ai.settings.write"))


class AIGeneralPromptRoute:
    def __init__(self, organization):
        self.organization = organization

    def get(self) -> AIGeneralPrompt:
        return AIGeneralPrompt(platform=Knowledge.platform(), organization=self.organization.text())


class AIChainsRoute:
    def __init__(self, chains):
        self.chains = chains

    def set(
        self,
        task: AIChainTask,
        payload: AIChainUpdate,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ) -> AIChainResponse:
        try:
            return self.chains.set(task, payload, _auth.actor_of(user))
        except AIChainInvalid as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc

    def reset(self, task: AIChainTask, user: dict = Depends(_auth.get_current_user)) -> AIChainResponse:  # noqa: B008
        return self.chains.reset(task, _auth.actor_of(user))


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
    chains = AIChainsRoute(automation_engine.ai_chains)
    router.add_api_route(
        "/chains",
        automation_engine.ai_chains.list,
        methods=["GET"],
        response_model=list[AIChainResponse],
        dependencies=[_READ],
        summary="The models of the assistant and the analysis: the chain each uses, its default and its override",
    )
    router.add_api_route(
        "/chains/{task}",
        chains.set,
        methods=["PUT"],
        response_model=AIChainResponse,
        dependencies=[_WRITE],
        summary="Choose the models of the assistant or the analysis, in place of the default from the environment",
    )
    router.add_api_route(
        "/chains/{task}",
        chains.reset,
        methods=["DELETE"],
        response_model=AIChainResponse,
        dependencies=[_WRITE],
        summary="Set the models of the assistant or the analysis back to the default from the environment",
    )
    return router
