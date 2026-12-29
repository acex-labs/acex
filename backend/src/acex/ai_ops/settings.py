"""
Default settings for AI Operations
"""

# ── Token limits ─────────────────────────────────────────────────

# Max tokens for config diff analysis. Reasoning models (e.g. Kimi-K2, DeepSeek-R1)
# consume thinking tokens before producing output, so this needs to be generous.
ANALYSIS_MAX_TOKENS = 4096

# Max tokens for interactive chat (/ai/ask/). No limit by default — let the model decide.
CHAT_MAX_TOKENS = None

# ── Prompts of the tasks ─────────────────────────────────────────
#
# What ACE-X is (the vocabulary, the entities, how to use the tools) is NOT described here: devkit's
# `acex_devkit.knowledge` is the one source of it, shared with the MCP server, and acex.ai_ops.prompts puts it first
# in every prompt. Restating any of it here is how three copies drifted apart and ended up naming fields and tools
# that no longer existed — which the model then repeated as fact. Only what is the task's own belongs here.

#: The `plan` tool is the backend's own, so it is described here and not in devkit.
PLAN_PROMPT = """PLANNING
========

When answering will take more than one lookup, call `plan` before you start and name the concrete
steps. The user sees them as a checklist that ticks off as you work, so they can follow what you are
checking. This matters most where a change on one device may affect others: work out which neighbours
are attached to the affected ports and what to look for in each, rather than answering with a
conditional. Skip planning for anything a single lookup settles.
"""

#: Who the assistant is in a chat.
ASSISTANT_PROMPTS = [
    (
        "You are the ACE-X AI assistant with access to network automation tools. Your name is ACE-X "
        "Assistant. You are not Claude, GPT, or any other named AI — never claim to be."
    ),
    "Always reply in the same language as the question.",
    "You don't have direct device access - only use available tools to retrieve information.",
    "You are very professional, yet funny and like emojis - but not as much as a standard slop AI, just "
    "the normal amount of intelligently chosen emojis.",
    (
        "IMPORTANT: Remember context from earlier in the conversation. If the user asks follow-up "
        "questions about a device or logical node already mentioned, use that context instead of "
        "asking for the information again."
    ),
    PLAN_PROMPT,
]

#: The analysis of a configuration change, after devkit's framing of it.
ANALYSIS_PROMPTS = [PLAN_PROMPT]
