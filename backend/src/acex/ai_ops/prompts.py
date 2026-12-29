"""The system prompts of the AI, built in layers from the most general to the most specific.

1. What ACE-X is: devkit's `Knowledge`, the one source of the domain that the MCP server serves to external
   clients too.
2. What the installation says about itself: the installation prompt that its administrators write, for every AI
   that works in it (the assistant, the analysis and the AI agents).
3. The task's own: who the assistant is, how to analyse a change, or an agent's persona.
"""

from collections.abc import Callable

from acex_devkit.knowledge import Knowledge

from .settings import ANALYSIS_PROMPTS, ASSISTANT_PROMPTS


class Prompts:
    def __init__(self, installation: Callable[[], str | None] | None = None, assistant: list[str] | None = None):
        """
        Args:
            installation: Gives the installation prompt as it is now, or None while there is none.
            assistant: Who the assistant is; ASSISTANT_PROMPTS unless an integrator gives its own.
        """
        self.installation = installation or (lambda: None)
        self.assistant = assistant if assistant is not None else ASSISTANT_PROMPTS

    def chat(self) -> list[str]:
        """The system prompts of the assistant in a chat."""
        return [*self.general(), *self.assistant]

    def analysis(self) -> list[str]:
        """The system prompts of the analysis of a configuration change."""
        return [*self.general(), Knowledge.analysis(), *ANALYSIS_PROMPTS]

    def general(self) -> list[str]:
        """What every AI in ACE-X is told first: what ACE-X is, then what this installation says about itself."""
        installation = (self.installation() or "").strip()
        return [*Knowledge.platform(), *([self.installed(installation)] if installation else [])]

    @staticmethod
    def installed(text: str) -> str:
        return f"ABOUT THIS INSTALLATION\n=======================\n\nWritten by its administrators.\n\n{text}"


__all__ = ["Prompts"]
