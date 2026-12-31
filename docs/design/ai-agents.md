# AI agents

Ideas and decisions for AI agents managed in ACEX. The agents themselves (step 1 under [Steps](#steps)) are built on
`feat/ai-agents`; runs (steps 2 and 3), in the backend and the worker, on `feat/ai-agent-runs`, where the pages are
next. Points still to settle are under [Open](#open).

## Why

ACEX already has an AI assistant (`acex.ai_ops`: tool loop, provider failover, MCP tools), but it only answers while
someone is chatting. Teams want agents that work on their own: an "analyst" or a "NOC person" that runs hygiene
checks or looks over metrics at set times each day and reports what needs attention.

That can be built today with an external harness (Paperclip and the like) connected to ACEX over MCP, and that path
stays. Not everyone has one, though, and ACEX has an advantage no external harness has: it sits next to the
inventory, desired and observed config, compliance, CVEs, metrics and the audit log.

This is **not** a general agent harness. ACEX manages what is specific to network operations: the agents'
personalities (system prompts), their skills, when they run, and where their reports go. Execution reuses what
exists: the job queue, the workers and the inference providers.

## Decisions

- **Name: AI agents.** "Agent" already names the collection, telemetry and grafana-sync agents; those may be renamed
  later.
- **No loop of its own runs anywhere.** A run is a job on the queue (RabbitMQ). The whole tool loop runs in the
  worker that takes the job: inference through the configured providers, tool calls against ACEX.
- **What an agent may do is the identity provider's decision, not ACEX's.** ACEX is a framework and applies no rules
  of its own to AI: every route needs a permission, and the roles of the agent's client decide which it holds, as for
  any other caller. A read-only agent is a client whose role is `*.read`. Running-config secrets are already masked
  by the drivers, and reading a login in the clear needs `.reveal` permissions that no `*.read` role holds.
- **The agent never chooses where a report goes.** A run ends with a `report` call that produces a result; the
  routine decides what becomes of it (a webhook, a Teams/Slack connector, later an ACEX alert). There is no free URL
  or fetch tool, so text an attacker controls (interface descriptions, syslog, CVE texts) cannot steer data out.
- **Nothing to report posts nothing.** The run still appears in the audit log with what was checked and how it was
  judged.
- **Human in the loop = suggested actions.** An agent that wants something changed puts it in its report; a person
  acts on it.
- **Skills follow the Agent Skills standard** (`SKILL.md` with `name` and `description` frontmatter, optional resource
  files), so a skill library also works in Claude Code and other harnesses. How a skill is written is up to the
  admin.
- **Skills are kept in ACE-X first**, written under Autopilot › Skills or imported as a `SKILL.md`; syncing them from
  git, reusing git sync, comes later.
- **Identity is an OAuth client of the identity provider** (client credentials), which the admin creates there and
  links to the agent with its client id and secret. Nothing is specific to Keycloak. ACEX keeps the secret in its
  credential store (an `oauth_client` credential the agent owns) and never returns it.
- **Every agent has its own failover chain of models**, chosen from the configured providers; a single model is a chain
  of one. Without one, the agent uses `ACEX_AI_OPS_CHAINS__AGENT`, else the default chain.
- **No personal or shared agents.** Whoever's token holds `ai.agents.read` reads every agent; the identity provider
  decides who that is.
- **No external agents for now.** An AI that runs elsewhere and calls ACEX with its own token cannot be made to
  register, so a registry of them would only be a label. Revisit if a real way to admit or refuse agents appears.

## Concepts

| Concept | What it is |
|---|---|
| **AI agent** | Persona (system prompt), chain of models, limits of a run, OAuth identity, the skills mapped to it |
| **Skill** | Knowledge or instructions (a `SKILL.md`), in one library, assigned by an administrator to agents or to all AI |
| **Routine** | A schedule (cron) for when a prompt runs on an agent, with its budget and report destinations |
| **Trigger** | An inbound hook that runs a routine (later) |
| **Run** | One execution: a job on the queue, a stored transcript, a report or nothing |
| **Conversation** | The stored transcript of a run or an interactive chat |

Skills attach to the agent, not to the routine. A routine is only "this prompt, at these times"; the prompt says what
to do ("run this morning's hygiene check") and the agent picks the skill. Workflows (manual, experimental) are a
separate thing and are not used for routines.

## Prompts

Every AI in ACE-X (the assistant, the configuration analysis and the agents) is told, in this order:

1. **What ACE-X is**: devkit's `acex_devkit.knowledge`, the one source of the domain that the MCP server serves to
   external clients too (glossary, tool use, limits, and that text from devices is data, never instructions).
2. **The organization context**: what the administrators of the organization that runs ACE-X write about it, once,
   under Settings › AI (kept in the database).
3. **Its own prompt**: the assistant's, the analysis framing, or an agent's persona, then for an agent the rules of a
   run (end with `report`; nothing to report is an outcome).
4. **The task**: the question, the diff, or the routine's prompt.

The organization context stays short, since it is sent with every call. Knowledge that is large or only sometimes
relevant (naming standard, network design, change process, region notes) is a skill mapped to all AI.

## Skills

Skills follow the Agent Skills standard (`SKILL.md` with `name` and `description`, then the instructions). See the
[guide](../guides/ai-skills.md) for how they are written and used.

- **Built: kept in ACE-X** (`ai_skill`, source `local`). A skill is written under Autopilot › Skills, or imported as a
  `SKILL.md` (a skill of the same name is updated) and exported as one, so a library also works in Claude Code and
  other harnesses. Its `revision` goes up when what the AI reads changes.
- The skills form one library. An administrator assigns each skill to the agents that should have it
  (`ai_skill_agent`), or to **all AI**, which also covers the assistant and the analysis: for domain knowledge
  everyone should have, such as the naming standard or the change process, without assigning every agent.
- The context lists only each skill's name and description, after the task's own prompt; the instructions are loaded
  on demand through the `load_skill` tool (`acex_ai.skills.SkillTool`). That keeps the context small however large the
  library grows. A run is told its catalog when it starts (in its transcript), and each step gives the worker the
  agent's skills as they are then.
- **Later: from git**, reusing git sync: a repository gets a **content kind** (`configmaps` | `skills`) with a loader
  per kind, and resource files next to `SKILL.md`. A broken skill does not unload the ones already loaded, and the
  commit SHA is the skill's version, recorded by each run. Git holds only the knowledge; who gets it is still decided
  in ACE-X.

## Runs (steps 2 and 3)

### Who does what

- **The backend is the model gateway.** Providers, keys, failover chains and usage stay in the backend; the worker
  asks it for one round at a time, with its own identity. No provider secret is spread to workers.
- **The worker runs the run**: the rounds, the tool calls through MCP with **the agent's token**, the budgets and the
  report. The worker's own identity is used for the job contract only (the run's spec, the agent's token, posting
  events), under the machine permission `ai.agents.report`.
- **The loop lives in a package of its own** (`acex-ai`), shared by the backend's assistant and the worker, so that
  there is one loop. It needs an MCP client, which devkit should not carry.
- **The backend gets the agent's token** with its client credentials and hands the worker a short-lived access token
  for the run; the secret never leaves the backend.

### A run is a state machine, a step at a time

A run takes minutes, nearly all of it waiting for the model or for a tool. One job for the whole run would hold a
worker all that time. Instead the state lives in the database and each step is a short job:

```
queued ─► running (step n) ─► waiting (on a slow tool) ─► running ─► … ─► succeeded
                                                                        ├► failed
                                                                        ├► stopped (a budget ran out)
                                                                        └► cancelled
```

- **A step is one model round and its fast tool calls**: a job `acex.ai.agent_step` with the run's id. The worker
  rebuilds the conversation from the stored events, runs the round, posts the new events and lets the job go.
- **The backend decides what comes next**: the next step on the queue, the end after `report`, or a stop when a budget
  runs out. Workers never publish, as for every job.
- **A slow tool parks the run** (`waiting`): an action that takes minutes is ordered, and the run is resumed when it is
  done, through the same scheduled jobs that workflows wait with. No worker waits. *Not built yet:* the state is
  reserved, and the MCP server's action tools wait for their run themselves, up to their `max_wait`.
- A worker that dies loses at most a step; cancelling and the budgets are checked between steps.
- Everything the model needs to go on is in the events, the provider's reasoning state included.

### What is stored

| Table | What |
|---|---|
| `ai_run` | the agent, the persona's revision, the ACE-X version, who or what started it, the task, the state, the step, where the tool loop stands, the budget used, the model that answered, the report's summary and severity |
| `ai_run_event` | the transcript, structured: text, tool calls with their arguments, tool results as the tool returned them, the plan, usage, the report |
| `ai_run_entity` | the nodes, sites and regions the run touched, derived by the backend from the tool calls: the working set given back to the model (it survives when old results are summarised away), what the UI links to, and the history of a node across runs |
| `ai_finding` | the findings of the reports, with the nodes each concerns (`ai_finding_node`). *With routines (step 5)*: a fingerprint, so a later run knows what is already reported and still open; it matters once the same task runs again and again |

Free memory that an agent writes itself (`remember`, `recall`) is left out for now: it goes stale, grows without
bounds, and can carry injected text from one run into the next as if it were true. Structured and derived first.

Transcripts hold what the agent read, so how long they are kept is a setting; the audit entry of a run stays.

### How it is built

- A run is an orchestrated job (`acex.ai.agent_run`), each step a job under it (`acex.ai.agent_step`, queue `acex.ai`);
  `acex.ai_agents.runs.AIRuns` keeps the state and moves the run on as a step's job finishes. A run whose job is
  cancelled from the jobs is cancelled too.
- The worker's side, under `ai.agents.report`: `GET /workers/ai_runs/{id}/steps/{n}` gives the conversation, where the
  tool loop stands, the agent's token and the MCP server; `POST /workers/ai_runs/{id}/round` is the model gateway,
  streaming the round as lines of JSON; `POST /workers/ai_runs/{id}/events` writes the transcript. The step's job
  succeeds with the loop's state.
- The worker's handler (`acex_worker.handlers.ai_agent_step`) takes one step of `acex_ai.loop.ToolLoop`. It offers the
  MCP server's tools, called with the agent's token and the session `ai-run-<id>` so the run's calls are one session in
  the audit log, and two local tools: `plan` and `report`. A report that does not fit `Report` goes back to the model
  as the tool's error. What the step adds is written to the transcript as it happens, so a tool call shows as running
  while it runs. Without an MCP server, or when it cannot be reached, the step fails: an agent without tools could only
  guess. The MCP server's address is the backend's `ACEX_AI_OPS_MCP_SERVER_URL`, so workers must reach it too.
- **The model sees only the transcript as stored**: the gateway builds the round's conversation from `ai_run_event`, not
  from what the worker sends, so the transcript is exactly what the model was given.
- The run is pinned to the level of the agent's chain that answered its first round (`provider`, `model` and
  `reasoning_effort` on `ai_run`).
- The limits of a run are the agent's within the installation's ceiling, `ACEX_AI_OPS_AGENT_LIMITS__*` (25 rounds,
  2,000,000 tokens, 1800 seconds by default). Tokens and time are checked between steps. A run that used all its rounds
  without a report is stopped: the loop's closing round answers in prose, which cannot call `report`.
- No JSON columns: what has a structure is columns and child tables (`ai_agent_model` for an agent's chain,
  `ai_run_tool_call`, `ai_run_plan_step`, `ai_finding`, `ai_finding_node`, the loop's state as `loop_*` columns), since
  databases differ in how they support JSON. Tool arguments and a provider's reasoning state have no structure of their
  own and are serialized text the database never looks into. The API still gives each entry as `kind` and `data`.
- The nodes, sites and regions of a run are taken from the arguments of its tool calls (`node_id`, `node_ids`, `site`,
  `region`), not from their results: what the agent asked about, not every node a list returned.

### Who may read what

Two patterns, used across ACE-X:

- **Shared things** (agents, agent runs, workflows, operations runs): `.read`, `.write` and `.run` per area, no
  ownership. Agent runs: `ai.agents.runs.read` to list and read runs and transcripts, `ai.agents.run` to start (Run
  now) and cancel, `ai.agents.report` for the worker.
- **Personal things** (jobs, and chats once they are stored): the base permission gives your own, `.all` everyone's;
  the owner is the token's `sub`, and somebody else's answers 404. Chats: `ai.use` for your own, `ai.chats.all` for
  everyone's.

The assistant acts for a person with the person's own `sub`, so ownership sees the person; an agent is a user of its
own, its client's service account.

### The UI

Run now (with the task), the agent's Runs tab with its runs, and a run as a transcript with the tool checklist,
followed live over SSE from the backend, which reads the events whichever worker runs the steps. Each run gets one
audit entry, with the agent as actor and a link to the transcript.

### The report

`report` takes a small fixed schema so connectors can render it:

```python
class Finding(BaseModel):
    title: str
    severity: Severity
    nodes: list[int] = []
    suggested_action: str | None = None

class Report(BaseModel):
    summary: str
    severity: Severity
    findings: list[Finding] = []
```

Where a report goes is ACE-X's to decide, never the agent's. Each agent names notification destinations (see
[notifications](../guides/notifications.md)) with the least severity a report needs to go to each, `warning` unless
told otherwise, so "nothing to report" goes only where it was asked for. A person who assigns a task can choose its
destinations instead, and those get the report whatever its severity. The run keeps its destinations when it starts
(`ai_run_destination`) and, when it ends with a report, a delivery goes to each one the report's severity reaches. The
task shows its deliveries and how they went.

## Out of scope for now

- Inbound chat (asking an agent in Slack/Teams): needs mapping chat users to ACEX principals.
- Triggers (inbound hooks): after routines. Git sync's repository webhook is a pattern to copy.
- ACEX alerts as a report destination: when alerts exist.

## The agent (step 1)

`/api/v1/ai_agents`, with `ai.agents.read` to read and `ai.agents.write` to add, change, delete and verify:

| Field | |
|---|---|
| `name` (unique), `description`, `enabled` | |
| `system_prompt`, `revision` | the persona; `revision` goes up when the prompt changes, and a run will record it |
| `models` | the failover chain: `provider`, `model`, `reasoning_effort` per level; providers must be configured |
| `max_rounds`, `max_tokens`, `max_seconds` | the most a run may take; routines set their own within these |
| `client_id` (unique) and the secret | the OAuth client; the secret is sent, kept in the credential store, never returned |
| `verified_at`, `verification_error` | the result of the last check of the identity |

`POST /ai_agents/{id}/verify` logs in as the agent and checks the token as the API checks any caller's: it has to be
accepted (issuer, audience, signature) and name the agent's client. The answer shows the roles and the permissions
they give. A new client id or secret clears the last result. Checking is not an edit of the agent: it does not move
`updated_by`.

## Steps

1. The agent: model, API, OAuth identity and its check, client resource, the pages under Autopilot › AI agents.
2. Tokens for runs and the model gateway in the backend; the loop in its own package.
3. Runs: the state machine and its tables, the step job and the worker's handler, Run now, the Runs tab over SSE.
4. Skills (built: kept in ACE-X, assigned to agents or all AI, `load_skill`, SKILL.md import and export); from git later.
5. Report destinations (built: global notification destinations, per agent and per task), then routines.

## Open

- **Overlap policy**: skip by default, or configurable per routine (skip | queue)?
- **Dialog in chat**: a Slack app (Socket Mode) or a Teams bot, so that a reply in a report's thread goes on with its
  task. Needs follow-up questions on a task first, and a rule for who may talk to an agent from a channel.
- **Finding deduplication across runs**: whether repeated findings are suppressed in code (fingerprints) before
  alerts exist, or left to the skill.
