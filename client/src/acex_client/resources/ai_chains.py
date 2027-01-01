"""Models of the AI — `/ai_settings/chains`: the chain of models of the assistant (`chat`) and the analysis, chosen in
ACE-X in place of the default the environment gives them."""

from __future__ import annotations

from acex_devkit.models.ai_chain import AIChainResponse, AIChainUpdate

from acex_client.resources.base import ActionMixin, Resource, action


class AIChains(Resource, ActionMixin):
    """Models of the AI — `/ai_settings/chains`, one chain per task (`chat`, `analysis`)."""

    path = "/ai_settings/chains"

    @action("GET", "")
    def query(self) -> list[AIChainResponse]:
        """Each task's chain: the one it uses, its default from the environment and its override, if any."""

    @action("PUT", "{task}")
    def set(self, task: str, payload: AIChainUpdate) -> AIChainResponse:
        """Choose the task's chain. A provider that is not configured raises AcexValidationError."""

    @action("DELETE", "{task}")
    def reset(self, task: str) -> AIChainResponse:
        """Go back to the default from the environment."""
