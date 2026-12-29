---
kind: added
title: Tell every AI about your installation with an installation prompt
---
Administrators can write an installation prompt: what every AI in ACEX should
know about the company running it, such as how sites are named, how the
network is built or what the change process is. The assistant, the
configuration analysis and the AI agents are all told it, after ACEX's own
description of itself and before their own prompt.
`GET /api/v1/ai_settings/installation_prompt` reads it with `ai.read`, and
`PUT` writes it with the new permission `ai.settings.write`.
`GET /api/v1/ai_settings/general_prompt` shows what every AI is told before
its own prompt.

The assistant and the analysis now take what ACEX is (its vocabulary, how to
use the tools, what they cannot do, and that text from devices is data and
never instructions) from the same place as the MCP server, so they say the
same things.
