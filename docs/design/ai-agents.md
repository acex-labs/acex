# AI agents

Ideas and decisions for AI agents managed in ACEX. The agents themselves (step 1 under [Steps](#steps)) are built on
`feat/ai-agents`; the rest is planned. Points still to settle are under [Open](#open).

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
- **Skills are synced from git**, reusing git sync.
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
| **AI agent** | Persona (system prompt), chain of models, limits of a run, OAuth identity, skills (later) |
| **Skill** | Instructions (`SKILL.md` + resources) from a git repository |
| **Routine** | A schedule (cron) for when a prompt runs on an agent, with its budget and report destinations |
| **Trigger** | An inbound hook that runs a routine (later) |
| **Run** | One execution: a job on the queue, a stored transcript, a report or nothing |
| **Conversation** | The stored transcript of a run or an interactive chat |

Skills attach to the agent, not to the routine. A routine is only "this prompt, at these times"; the prompt says what
to do ("run this morning's hygiene check") and the agent picks the skill. Workflows (manual, experimental) are a
separate thing and are not used for routines.

## Skills

The agent's context lists only each skill's name and description. The full `SKILL.md` and its resources are loaded
on demand through a `load_skill` tool. That keeps the context small however large the library grows.

Git sync today loads ConfigMaps (Python files). A repository gets a **content kind** (`configmaps` | `skills`) with a
loader per kind. What git sync already does carries over:

- A broken skill does not unload the ones already loaded.
- The commit SHA is the skill's version, and each run records which SHA it used, so a changed skill never changes a
  routine's behaviour silently.

## Runs

```
routine (cron) ──► job on the queue ──► worker
                                          ├─ fetch agent, prompt, skills       (worker's own credentials)
                                          ├─ get a token for the agent          (agent's identity)
                                          ├─ tool loop: inference + MCP tools   (agent's token)
                                          ├─ store transcript                   (worker's own credentials)
                                          └─ report ──► destinations of the routine
```

- The backend gets the agent's token with its client credentials and hands the worker a short-lived access token for
  the run; the secret never leaves the backend.
- The worker's own API credentials are used for the job contract only: fetching the job, the agent, the prompt and
  the skills, reporting status and storing the transcript. **Every tool call the model makes runs with the agent's
  token**, through MCP, exactly as a user's chat does today. Otherwise the agent's identity would mean nothing.
- The tool loop (`acex.ai_ops.loop.ToolLoop`) is reused. Its typed events (`ToolCallEvent`, `PlanEvent`,
  `UsageEvent`) are stored as the transcript instead of only streamed, so the UI can both follow a run live and show
  its history.
- **Budgets**: max rounds, tokens and wall time are set on the routine; the agent has a general ceiling. A run gets
  the lower of the two, so a routine never gets more than its agent allows.
- **Overlap**: if the previous run of a routine is still going when the next one is due, the new one is skipped
  (proposal, see Open).
- **Run now / dry run**: runs a routine (or a free prompt on an agent) and shows the report in the UI without sending
  it anywhere. Needed from day one to iterate on prompts and skills.

### The report

`report` takes a small fixed schema so connectors can render it, for example:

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

No report, or an explicit "nothing to report", sends nothing.

## Conversations and the audit log

One **conversation** table holds both interactive chats and runs, with an `origin` (`chat` | `routine` | `trigger`).
That also gives the long-wanted storing of whole chats.

Following the audit log's rule (decisions in the audit log, observations in domain tables):

- the full transcript (tool calls, results, reasoning) is stored in the conversation;
- the audit log gets one entry per run, with the agent as actor: what was checked, the judgment, the report if any,
  and a link to the transcript.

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
2. Tokens for runs: the backend gets the agent's token and hands the worker a short-lived one.
3. Run now: the job type, the worker handler that runs the tool loop, and the conversation table.
4. Skills from git.
5. Routines, and report destinations.

## Open

- **Overlap policy**: skip by default, or configurable per routine (skip | queue)?
- **Report destinations**: which chat connectors come first, and how a destination is configured and shared between
  routines.
- **Finding deduplication across runs**: whether repeated findings are suppressed in code (fingerprints) before
  alerts exist, or left to the skill.
