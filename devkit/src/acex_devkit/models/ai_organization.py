"""The organization context: what the administrators of the organization that runs ACE-X tell every AI in it, the
assistant, the analysis and the AI agents. It comes after ACE-X's own description of itself and before the task's own
prompt."""

from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse


class AIOrganizationContextUpdate(BaseModel):
    #: Markdown: the company, how its network is named and built, its processes. Empty for none.
    text: str = Field("", max_length=20000)


class AIOrganizationContextResponse(AIOrganizationContextUpdate, AuthoredResponse):
    pass


class AIGeneralPrompt(BaseModel):
    """What every AI in ACE-X is told before its own prompt, in order."""

    #: What ACE-X is, from the code: the same everywhere.
    platform: list[str]
    #: What the administrators wrote about the organization; empty for none.
    organization: str = ""


__all__ = ["AIGeneralPrompt", "AIOrganizationContextResponse", "AIOrganizationContextUpdate"]
