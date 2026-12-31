---
kind: fixed
title: MCP tools keep their arguments with mcp 2
---
mcp 2 renamed a tool's `inputSchema` to `input_schema`. The toolbox now reads
either, so a worker or backend with mcp 2 installed offers ACE-X's tools to the
model with their arguments instead of failing when it lists them.
