---
kind: added
title: The audit log names the client each entry came through
---
Every entry of the audit log now names the client it came through, as the
token's `azp` says: the web interface, an agent, the AI assistant acting for a
person, or an AI client over MCP. `GET /audit` filters on it with `client`.
Entries written before have none.
