---
kind: fixed
title: What the AI assistant looks up is counted to your session
audience: admin
---
The AI assistant asks ACEX through the MCP server. It now passes on the session id of your browser tab, so the audit
log shows those lookups together with what you did yourself, also when you follow a bug report. Before, each question
was recorded under an id of its own.
