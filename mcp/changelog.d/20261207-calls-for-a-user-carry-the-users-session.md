---
kind: added
title: The assistant's calls carry the session of the user it acts for
---
A call the AI assistant makes to ACEX for a person now carries a session id in the header `X-ACEX-Session`, so that the
audit log, where calls are recorded, can tell what that person's session did. The id is the one the caller sent in
the same header to the MCP server, or else one made from the MCP session (`mcp-` and its id), so that what the
assistant does in one conversation is one session. Over stdio the server uses a session id of its own. Nothing is
needed to switch it on.
