---
kind: added
title: Run an AI agent on a task and follow its run
audience: admin
---
`POST /api/v1/ai_agents/{id}/runs` starts a run of an agent on a task. The run
goes a step at a time on the workers: each step is one model round and the tool
calls it made, as the agent's own identity. Provider keys stay in the backend,
which answers each round as the model gateway. A run ends with the agent's
report, or stops when it has used its rounds, tokens or time.

`/api/v1/ai_runs` lists the runs, `/ai_runs/{id}` shows a run with its report
and the nodes, sites and regions it asked about, and `/ai_runs/{id}/stream`
follows its transcript live (server-sent events). A run can be cancelled.

New permissions: `ai.agents.runs.read` reads every run and its transcript,
`ai.agents.run` starts and cancels runs, and `ai.agents.report` lets a worker
run the steps (`*.report` covers it). A transcript holds what the agent read
with its own roles, so give `ai.agents.runs.read` with the agents' roles in
mind. The ceiling of every run is set with `ACEX_AI_OPS_AGENT_LIMITS__MAX_ROUNDS`
(25), `__MAX_TOKENS` (2,000,000) and `__MAX_SECONDS` (1800); an agent's own
limits apply within it. The workers run the steps from the `acex.ai` queue.
