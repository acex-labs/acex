---
kind: added
title: The tool loop of ACEX's AI, a step at a time
audience: developer
---
`acex_ai` holds the conversation types, the events, the toolbox and `ToolLoop`, moved out of the backend so that the
worker can run AI agents with the same loop. `ToolLoop.step()` runs one model round and its tool calls and moves a
`LoopState` on, which is plain data; `run()` runs every step of a request. Local tools are `LocalTool` subclasses, and
the model is anything that is a `ModelSession`.
