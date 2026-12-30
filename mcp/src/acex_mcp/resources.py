"""What ACE-X is, in the words the tools use, served to any client as resources.

An external client (Claude Desktop, Cursor) has no ACE-X system prompt, so if it
is not here the client does not know it. The texts are devkit's
`acex_devkit.knowledge`, the one source of the domain that the backend builds
its own prompts from too; the entity reference is generated from the models.
"""

from datetime import UTC, datetime

from acex_devkit.knowledge import Knowledge
from fastmcp import FastMCP


def register(mcp: FastMCP) -> None:

    @mcp.resource("acex://glossary", name="ACE-X glossary", mime_type="text/plain")
    def glossary() -> str:
        """The vocabulary of ACE-X — desired vs observed vs running, and the
        entities the tools address. Read this before answering configuration
        questions."""
        return Knowledge.glossary()

    @mcp.resource("acex://entities", name="ACE-X entity reference", mime_type="text/plain")
    def entities() -> str:
        """Field-level reference for ACE-X entities, generated from the backend's
        own models."""
        return Knowledge.entities()

    @mcp.resource("acex://capabilities", name="ACE-X MCP capabilities", mime_type="text/plain")
    def capabilities() -> str:
        """What this server can and cannot do. It is read-only."""
        return Knowledge.limits()

    @mcp.resource("acex://now", name="Current server time", mime_type="text/plain")
    def now() -> str:
        """The current UTC time, for resolving relative dates like "yesterday"
        or "the day before yesterday at 19:00" into the ISO timestamps the
        tools accept."""
        current = datetime.now(UTC)
        return (
            f"Current time (UTC): {current.replace(microsecond=0, tzinfo=None).isoformat()}\n"
            f"Weekday: {current.strftime('%A')}\n"
            "\n"
            "Use this to turn a relative date into an ISO timestamp for the `at` "
            "and `before` arguments. All ACE-X timestamps are UTC."
        )
