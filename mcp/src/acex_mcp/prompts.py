"""Reusable analysis tasks, offered to any client.

These are exposed as MCP prompts so an external client gets ACE-X's analysis
framing without having to be told it. The framing and the tasks are devkit's
`acex_devkit.knowledge`, which the backend's own analysis uses too.
"""

from acex_devkit.knowledge import Knowledge
from fastmcp import FastMCP


def register(mcp: FastMCP) -> None:

    @mcp.prompt(description=Knowledge.ANALYSIS_TASKS["explain"])
    def explain_config_change(diff: str, context: str = "") -> str:
        return f"{Knowledge.analysis()}\n{Knowledge.analysis_task('explain', diff, context)}"

    @mcp.prompt(description=Knowledge.ANALYSIS_TASKS["risk_assessment"])
    def assess_config_risk(diff: str, context: str = "") -> str:
        return f"{Knowledge.analysis()}\n{Knowledge.analysis_task('risk_assessment', diff, context)}"

    @mcp.prompt(description=Knowledge.ANALYSIS_TASKS["alignment"])
    def assess_config_alignment(diff: str, context: str = "") -> str:
        return f"{Knowledge.analysis()}\n{Knowledge.analysis_task('alignment', diff, context)}"
