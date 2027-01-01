"""The chains of models of ACE-X's own AI: the assistant and the analysis of a configuration. The environment gives each
its default chain; a chain chosen in ACE-X overrides it until it is reset."""

from typing import Literal

from pydantic import BaseModel, Field

from acex_devkit.models.ai_ops import AiChainLevel

#: The tasks whose chain can be chosen in ACE-X: the assistant (`chat`) and the analysis of a configuration.
AIChainTask = Literal["chat", "analysis"]


class AIChainUpdate(BaseModel):
    #: The models to try, in order: a level is tried when the one before it fails.
    levels: list[AiChainLevel] = Field(min_length=1)


class AIChainResponse(BaseModel):
    task: AIChainTask
    #: What the task uses now: the override's levels whose provider is configured, else the default.
    levels: list[AiChainLevel]
    #: What the environment gives the task: its own chain, else the default chain. Empty while AI is not configured.
    default: list[AiChainLevel]
    #: The chain chosen in ACE-X; None while the task uses the default.
    override: list[AiChainLevel] | None = None
    #: The levels of the override whose provider is no longer configured. They are skipped.
    unavailable: list[AiChainLevel] = []


__all__ = ["AIChainResponse", "AIChainTask", "AIChainUpdate"]
