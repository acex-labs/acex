"""The system prompts of the AI, built in layers from the most general to the most specific.

1. What ACE-X is: devkit's `Knowledge`, the one source of the domain that the MCP server serves to external
   clients too.
2. What the organization says about itself: the organization context that its administrators write, for every AI
   that works in ACE-X (the assistant, the analysis and the AI agents).
3. The task's own: who the assistant is, how to analyse a change, or an agent's persona and the rules of a run.
"""

from collections.abc import Callable

from acex_devkit.knowledge import Knowledge

from .settings import AGENT_RUN_PROMPTS, ANALYSIS_PROMPTS, ASSISTANT_PROMPTS


class Prompts:
    def __init__(self, organization: Callable[[], str | None] | None = None, assistant: list[str] | None = None):
        """
        Args:
            organization: Gives the organization context as it is now, or None while there is none.
            assistant: Who the assistant is; ASSISTANT_PROMPTS unless an integrator gives its own.
        """
        self.organization = organization or (lambda: None)
        self.assistant = assistant if assistant is not None else ASSISTANT_PROMPTS

    def chat(self) -> list[str]:
        """The system prompts of the assistant in a chat."""
        return [*self.general(), *self.assistant]

    def analysis(self) -> list[str]:
        """The system prompts of the analysis of a configuration change."""
        return [*self.general(), Knowledge.analysis(), *ANALYSIS_PROMPTS]

    def agent(self, persona: str) -> list[str]:
        """The system prompts of a run of an AI agent: its persona, then how a run goes."""
        return [*self.general(), *([persona.strip()] if persona.strip() else []), *AGENT_RUN_PROMPTS]

    def general(self) -> list[str]:
        """What every AI in ACE-X is told first: what ACE-X is, then what the organization says about itself."""
        organization = (self.organization() or "").strip()
        return [*Knowledge.platform(), *([self.about_the_organization(organization)] if organization else [])]

    @staticmethod
    def about_the_organization(text: str) -> str:
        return (
            "ABOUT THE ORGANIZATION\n======================\n\n"
            f"Written by the administrators of the organization that runs ACE-X.\n\n{text}"
        )


__all__ = ["Prompts"]
