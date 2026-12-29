"""What the administrators of an installation tell every AI that works in it: the assistant, the analysis and the AI
agents. It comes after ACE-X's own description of itself and before the task's own prompt."""

from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse


class AIInstallationPromptUpdate(BaseModel):
    #: Markdown: the company, how its network is named and built, its processes. Empty for none.
    text: str = Field("", max_length=20000)


class AIInstallationPromptResponse(AIInstallationPromptUpdate, AuthoredResponse):
    pass


class AIGeneralPrompt(BaseModel):
    """What every AI in this installation is told before its own prompt, in order."""

    #: What ACE-X is, from the code: the same for every installation.
    platform: list[str]
    #: What the administrators wrote about the installation; empty for none.
    installation: str = ""


__all__ = ["AIGeneralPrompt", "AIInstallationPromptResponse", "AIInstallationPromptUpdate"]
