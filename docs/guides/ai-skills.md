# Skills of the AI

A **skill** is knowledge or instructions that an AI in ACE-X loads when a task needs it: how to run the morning
hygiene check, how nodes are named, what a report for the change board looks like. Skills follow the
[Agent Skills](https://agentskills.io) standard, so a skill written for ACE-X also works in Claude Code and other
harnesses, and the other way round.

The skills form one library, kept under **Autopilot › Skills**.

## What it takes

- `ai.agents.read` to see the skills, `ai.agents.write` to add, change, assign, import and delete them.
- Workers that run agents' steps do not need anything new. A worker older than skills runs a step without
  `load_skill`, so its agent knows the names of its skills but cannot load them.

## A skill

| Field | |
|---|---|
| `name` | Lowercase letters, digits and single hyphens, at most 64 characters: `uplink-check` |
| `description` | What the skill does and when to use it, at most 1024 characters. It is all an AI sees until it loads the skill, so say when it applies |
| `instructions` | Markdown: what the AI reads when it loads the skill |
| `all_ai` | Every AI has it: every agent, the assistant and the analysis of a configuration change |
| `agent_ids` | The agents it is assigned to |

Each AI is told the name and description of every skill it has, after its own prompt, and loads a skill's
instructions with its `load_skill` tool when a task matches. A large library therefore costs little context. Keep
the descriptions specific, because they decide when a skill is used.

`revision` goes up each time the description or the instructions change. A task's transcript shows the skills its
agent was told about and each skill it loaded, with what it read.

## Who has a skill

- **Agents it is assigned to.** Assign it in the library, on the skill's card.
- **All AI.** For knowledge everyone should have, such as the naming standard or the change process. That also covers
  the assistant and the analysis, and agents added later.

An agent's **Skills** tab shows the skills it has, both kinds.

## SKILL.md

A skill imports and exports as a `SKILL.md`:

```markdown
---
name: uplink-check
description: How to check the uplinks of a site. Use it when asked whether a site's uplinks are healthy.
---

# Uplink check

1. List the site's nodes with their roles.
2. For each distribution switch, read the LLDP neighbours and the state of each uplink.
3. Report a finding per uplink that is down or flapping, with the nodes it concerns.
```

Importing a `SKILL.md` whose name is already in the library replaces that skill's description and instructions and
keeps whom it is assigned to. Other frontmatter (`license`, `allowed-tools`, `metadata`) is not kept, and neither are
resource files next to the `SKILL.md`: put what they hold in the instructions.

## The API

| | |
|---|---|
| `GET /api/v1/ai_skills` | Every skill; `?agent_id=` gives those an agent has |
| `POST /api/v1/ai_skills`, `PATCH`/`DELETE /api/v1/ai_skills/{id}` | Add, change (`agent_ids` replaces the assignments), delete |
| `POST /api/v1/ai_skills/import` | `{"markdown": "..."}`: add the skill of a `SKILL.md` (201) or update the one of the same name (200) |
| `GET /api/v1/ai_skills/{id}/skill.md` | The skill as a `SKILL.md` |

The client has the same as `client.ai_skills`.

## Not yet

- Skills from git, through git sync, with resource files and the commit as the version.
