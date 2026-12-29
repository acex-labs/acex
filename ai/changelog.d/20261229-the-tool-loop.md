---
kind: added
title: The tool loop of ACEX's AI, a step at a time
audience: developer
---
`acex_ai` holds the conversation types, the events, the toolbox and `ToolLoop`, moved out of the backend so that the
worker can run AI agents with the same loop. `ToolLoop.step()` runs one model round and its tool calls and moves a
`LoopState` on, which is plain data (`dump()`, `load()`); `run()` runs every step of a request, and the conversation
ends with the answer. Local tools are `LocalTool` subclasses, and the model is anything that is a `ModelSession`.
`Codec` writes the conversation and a model's stream as JSON and reads them back, for a run's transcript and the rounds
a worker asks the backend for.
