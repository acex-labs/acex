"""Assembly of the MCP server."""

import logging

from acex_devkit.knowledge import Knowledge
from fastmcp import FastMCP

from . import prompts, resources, tools
from .auth import build_auth
from .config import settings
from .middleware import CallerTokenMiddleware, ToolLoggingMiddleware

#: What a client is told when it connects: devkit's description of ACE-X and of its tools, and where the vocabulary is.
INSTRUCTIONS = "\n\n".join(
    [
        Knowledge.about(),
        "Read the acex://glossary resource before answering configuration questions: ACE-X distinguishes desired "
        "configuration from observed snapshots, and the difference matters. acex://now gives the current time.",
        Knowledge.tools(),
        Knowledge.untrusted(),
    ]
)


def create_app() -> FastMCP:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    mcp = FastMCP(
        "ACE-X",
        instructions=INSTRUCTIONS,
        auth=build_auth(),
    )

    mcp.add_middleware(CallerTokenMiddleware())
    mcp.add_middleware(ToolLoggingMiddleware())

    tools.register_all(mcp)
    resources.register(mcp)
    prompts.register(mcp)

    return mcp


def run() -> None:
    """Entry point for the `acex-mcp` command."""
    mcp = create_app()
    if settings.is_stdio:
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="http", host=settings.host, port=settings.port, path=settings.path)
