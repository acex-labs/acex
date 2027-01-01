"""AI Ops: the chat and config-analysis tasks, on top of the provider layer.

AIOpsManager   tasks, prompts, MCP session
  ToolLoop     rounds, tool calls, UI events          (acex_ai.loop, shared with the worker)
    ModelRouter  chains, failover, settings, cut-downs (router.py)
      adapter    one wire protocol to one endpoint     (adapters/)
"""

import logging
from collections.abc import Callable
from contextlib import AsyncExitStack

from acex.audit.requests import SESSION_HEADER
from acex_ai.events import PlanEvent, ToolCallEvent, UsageEvent
from acex_ai.loop import ToolLoop
from acex_ai.skills import Skill, SkillTool
from acex_ai.tools import LocalTool, PlanTool, Toolbox
from acex_ai.types import ConversationItem, Message
from acex_devkit.knowledge import Knowledge
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from .catalog import ModelCatalog
from .config import AIChainLevel, AIOpsSettings
from .delegation import Delegation
from .endpoints import Endpoints
from .errors import AllLevelsExhaustedError, ProviderError
from .navigate import NavigateEvent, NavigateTool
from .prompts import Prompts
from .router import ModelRouter
from .settings import ANALYSIS_MAX_TOKENS, CHAT_MAX_TOKENS

logger = logging.getLogger("acex.ai_ops")

#: The local tools each task is offered. `navigate_to` is a web-UI affordance and has no meaning in an analysis;
#: planning helps both.
CHAT_LOCAL_TOOLS: tuple[LocalTool, ...] = (PlanTool(), NavigateTool())
ANALYSIS_LOCAL_TOOLS: tuple[LocalTool, ...] = (PlanTool(),)

__all__ = [
    "AIOpsManager",
    "AllLevelsExhaustedError",
    "NavigateEvent",
    "PlanEvent",
    "ProviderError",
    "ToolCallEvent",
    "UsageEvent",
]


class AIOpsManager:
    def __init__(
        self,
        settings: AIOpsSettings,
        system_prompt: str | list[str] | None = None,
        organization: Callable[[], str | None] | None = None,
        skills: Callable[[], list[Skill]] | None = None,
        chains: Callable[[str], list[AIChainLevel]] | None = None,
    ):
        """
        Args:
            settings: Providers, models and per-task failover chains (see acex.settings.ai_ops).
            system_prompt: Who the assistant is in a chat; ASSISTANT_PROMPTS without it. What ACE-X is comes first
                in every prompt whatever this says (see acex.ai_ops.prompts).
            organization: Gives the organization context as it is now, read for every request.
            skills: Gives the skills every AI has as they are now, read for every request.
            chains: Gives the chain of models of a task, read for every request (see acex.ai_ops.chains); the
                settings' chains without it.
        """
        self.settings = settings
        self.endpoints = Endpoints(settings)
        self.catalog = ModelCatalog(settings, self.endpoints)
        self.router = ModelRouter(settings, self.endpoints, self.catalog, chains)
        self.delegation = Delegation(settings.token_exchange)

        if settings.mcp_server_url is None:
            logger.info("[AI] no MCP server url configured — starting with local tools only")

        assistant = [system_prompt] if isinstance(system_prompt, str) else system_prompt
        self.prompts = Prompts(organization, assistant)
        self.skills = skills or list

    # ------------------------------------------------------------------
    # Providers and models
    # ------------------------------------------------------------------

    async def list_models(self, provider_name: str, force_refresh: bool = False, include_all: bool = False):
        """A provider's models with metadata; see ModelCatalog.models."""
        return await self.catalog.models(provider_name, force_refresh=force_refresh, include_all=include_all)

    def providers_info(self) -> list[dict]:
        """Configured providers; the API layer adds models and health via list_models()."""
        return [
            {"name": p.name, "base_url": p.base_url, "api": p.api, "has_static_models": bool(p.models)}
            for p in self.settings.providers.values()
        ]

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    async def ask(
        self,
        prompt: str,
        conversation_history: list[dict] | None = None,
        context: str | None = None,
        extra_system_prompts: list[str] | None = None,
        model: str | None = None,
        access_token: str | None = None,
        session_id: str | None = None,
    ):
        """Stream a chat answer, with tool calling and conversation history.

        Args:
            prompt: The user's current question.
            conversation_history: Earlier turns, [{"role": "user"|"assistant", "content": "..."}].
            context: Page context (visible data), injected as a system message.
            extra_system_prompts: Added after the base prompts (the web UI's schema, skills, rules).
            model: Explicit model ("provider/model" or "model"); runs without failover.
            access_token: The token the assistant acts with for the requesting
                user (see Delegation), forwarded to the MCP tool server so
                lookups are authorized as the assistant on the user's behalf.
            session_id: The requesting user's session, forwarded with the token so
                the audit log counts the lookups to it.
        """
        skills = SkillTool(self.skills())
        conversation: list[ConversationItem] = [
            *(Message("system", p) for p in self.prompts.chat(skills.catalog())),
            *(Message("system", p) for p in extra_system_prompts or []),
            *([Message("system", f"Page context:\n{context}")] if context else []),
            *(
                Message(m["role"], m.get("content") or "")
                for m in conversation_history or []
                if m.get("role") in ("user", "assistant")
            ),
            Message("user", prompt),
        ]
        async for chunk in self._run(
            "chat",
            model,
            conversation,
            self.with_skills(CHAT_LOCAL_TOOLS, skills),
            access_token,
            CHAT_MAX_TOKENS,
            session_id,
        ):
            yield chunk

    async def analyze_config_diff(
        self,
        task: str,
        diff: str,
        context: str = "",
        model: str | None = None,
        access_token: str | None = None,
        session_id: str | None = None,
    ):
        """Stream a focused config-diff analysis.

        Has MCP tool access (LLDP neighbours, node configs) so it can verify a
        claim — like whether a downstream device still needs a VLAN being
        removed — against real data instead of only reasoning from the diff.
        Offers `plan` but not `navigate_to`, which is a web-UI concern.

        Args:
            task:    One of 'explain', 'risk_assessment', 'alignment'.
            diff:    Unified diff text (the config change to analyse).
            context: Optional freeform context (hostname, snapshot timestamps, ...).
            model:   Explicit model ("provider/model" or "model"); runs without failover.
            access_token: The token the assistant acts with for the user, forwarded to MCP.
            session_id: The requesting user's session, forwarded to MCP.
        """
        request = Knowledge.analysis_task(task, diff, f"{context}\n" if context else "")
        skills = SkillTool(self.skills())
        conversation: list[ConversationItem] = [
            *(Message("system", p) for p in self.prompts.analysis(skills.catalog())),
            Message("user", request),
        ]
        logger.info(f"[AI] analyze_config_diff: task={task} diff_len={len(diff)}")
        async for chunk in self._run(
            "analysis",
            model,
            conversation,
            self.with_skills(ANALYSIS_LOCAL_TOOLS, skills),
            access_token,
            ANALYSIS_MAX_TOKENS,
            session_id,
        ):
            yield chunk

    @staticmethod
    def with_skills(tools: tuple[LocalTool, ...], skills: SkillTool) -> tuple[LocalTool, ...]:
        """The local tools of a task, and `load_skill` when the AI has skills."""
        return (*tools, skills) if skills.skills else tools

    async def _run(
        self,
        task: str,
        model: str | None,
        conversation: list[ConversationItem],
        local_tools: tuple[LocalTool, ...],
        access_token: str | None,
        max_tokens: int | None,
        session_id: str | None,
    ):
        async with AsyncExitStack() as stack:
            mcp, mcp_tools = await self._open_mcp(stack, access_token, session_id)
            loop = ToolLoop(
                self.router.session(task, model),
                Toolbox(local_tools, mcp, mcp_tools),
                max_tokens=max_tokens,
            )
            async for chunk in loop.run(conversation):
                yield chunk

    # ------------------------------------------------------------------
    # MCP
    # ------------------------------------------------------------------

    def _mcp_client(self, access_token: str | None, session_id: str | None = None) -> Client | None:
        """An MCP client that acts as the caller.

        Built per request on purpose: transport headers are fixed at
        construction, so a shared client would send whichever user's token was
        set last to every concurrent user. The MCP server holds no credentials;
        it forwards this token to the ACE-X API, which authorizes the read.
        """
        if self.settings.mcp_server_url is None:
            return None
        headers = {"Authorization": f"Bearer {access_token}"} if access_token else {}
        if session_id:
            headers[SESSION_HEADER] = session_id
        return Client(StreamableHttpTransport(url=self.settings.mcp_server_url, headers=headers or None))

    async def _open_mcp(self, stack: AsyncExitStack, access_token: str | None, session_id: str | None = None):
        """Enter an MCP session for this request: (client, tools).

        Both are empty when MCP is unconfigured or unreachable — the request
        then runs with the local tools rather than failing.
        """
        mcp = self._mcp_client(access_token, session_id)
        if mcp is None:
            return None, []
        try:
            await stack.enter_async_context(mcp)
            return mcp, await mcp.list_tools()
        except Exception as exc:
            logger.warning(f"[AI] MCP unavailable, continuing without its tools: {exc}")
            return None, []
