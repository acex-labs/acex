---
kind: added
title: Workers run the steps of AI agents' runs
audience: admin
---
A worker takes the steps of AI agents' runs from the new queue `acex.ai`: one
model round, through the backend, and the tool calls it made, through the MCP
server with the agent's own token. Its service account needs
`ai.agents.report`, and it must reach the MCP server at the backend's
`ACEX_AI_OPS_MCP_SERVER_URL`. A worker of an earlier version does not ask for
the queue, so it never takes these jobs. The image now includes `acex-ai`.
