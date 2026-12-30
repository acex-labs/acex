import json
import logging
from typing import Literal

from acex.ai_ops.delegation import DelegationError
from acex.ai_ops.navigate import NavigateEvent
from acex.ai_ops.web_ui_context import WEB_UI_SYSTEM_PROMPTS
from acex.api import auth as _auth
from acex.api.auth import get_bearer_token
from acex.audit.requests import SESSION_HEADER, session_id_from
from acex.constants import BASE_URL
from acex_ai.events import PlanEvent, ToolCallEvent, UsageEvent
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

_READ = Depends(_auth.require_permission("ai.read"))
_USE = Depends(_auth.require_permission("ai.use"))

logger = logging.getLogger("acex.ai_ops")


class AskRequest(BaseModel):
    prompt: str
    messages: list[dict] = []
    context: str | None = None
    # Explicit model override: "provider/model" or "model" (first chain provider).
    # When omitted, the task's failover chain is used.
    model: str | None = None


class ConfigAnalysisRequest(BaseModel):
    task: Literal["explain", "risk_assessment", "alignment"]
    diff: str
    node_hostname: str | None = None
    snap_a_hash: str | None = None
    snap_b_hash: str | None = None
    snap_a_timestamp: str | None = None
    snap_b_timestamp: str | None = None
    model: str | None = None


def _session_id(request: Request) -> str | None:
    return session_id_from(request.headers.get(SESSION_HEADER))


def create_router(automation_engine):

    if not hasattr(automation_engine, "ai_ops_manager"):
        return None

    router = APIRouter(prefix=f"{BASE_URL}/ai_ops")
    tags = ["AI Operations"]

    aiom = automation_engine.ai_ops_manager

    async def delegated_token(access_token: str | None = Depends(get_bearer_token)) -> str | None:  # noqa: B008
        """The token the assistant acts with for the caller. Refused here, before an answer starts to stream, so that
        the caller gets the status and the reason."""
        try:
            return await aiom.delegation.token_for(access_token)
        except DelegationError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

    # HEAD lets the frontend detect whether AI ops is enabled
    @router.head("/ai/ask", tags=tags, dependencies=[_USE])
    async def ai_enabled():
        return {}

    @router.get("/providers", tags=tags, dependencies=[_READ])
    async def list_providers():
        """List configured AI providers enriched with health + available models.

        Model lists are cached per provider (~60s). A provider that is
        unreachable is still returned, with status "unreachable" and its
        static_models (if any) as the model list.
        """
        providers = []
        for info in aiom.providers_info():
            models = await aiom.list_models(info["name"])
            providers.append(
                {
                    **info,
                    "status": "ok" if models is not None else "unreachable",
                    "models": models or [],
                }
            )

        # Per-task chain overview so the frontend can pre-select defaults
        chains = {
            task: [{"provider": lvl.provider, "model": lvl.model} for lvl in aiom.settings.chain_for(task)]
            for task in ("default", "chat", "analysis", "agent")
            if aiom.settings.chains.get(task) or task == "default"
        }

        return {"providers": providers, "chains": chains}

    @router.get("/models", tags=tags, dependencies=[_READ])
    async def list_models(
        provider: str = Query(..., description="Provider name"),
        refresh: bool = Query(False, description="Bypass the model list cache"),
        include_all: bool = Query(False, description="Include non-chat models (embeddings, STT, rerank, image)"),
    ):
        """List models for one provider (cache-aware refresh endpoint)."""
        if provider not in aiom.settings.providers:
            raise HTTPException(status_code=404, detail=f"Unknown provider '{provider}'")
        models = await aiom.list_models(provider, force_refresh=refresh, include_all=include_all)
        if models is None:
            raise HTTPException(status_code=502, detail=f"Provider '{provider}' did not return a model list")
        return {"provider": provider, "models": models}

    def _sse(chunk) -> str:
        """One SSE frame. Everything that is not the assistant's prose arrives
        as a typed event, so the frontend can render it as its own element
        instead of finding it spliced into the text."""
        if isinstance(chunk, UsageEvent):
            return f"data: {json.dumps({'usage': chunk.data})}\n\n"
        if isinstance(chunk, NavigateEvent):
            return f"data: {json.dumps({'navigate': chunk.data})}\n\n"
        if isinstance(chunk, PlanEvent):
            return f"data: {json.dumps({'plan': {'goal': chunk.goal, 'steps': chunk.steps}})}\n\n"
        if isinstance(chunk, ToolCallEvent):
            payload = {"name": chunk.name, "status": chunk.status}
            if chunk.error:
                payload["error"] = chunk.error
            return f"data: {json.dumps({'tool_call': payload})}\n\n"
        return f"data: {json.dumps({'content': chunk})}\n\n"

    def _error(exc: Exception) -> str:
        """A failed request ends its stream with an error event instead of
        cutting the stream off, so the UI can say what went wrong."""
        logger.warning(f"[AI] request failed: {exc}")
        return f"data: {json.dumps({'error': str(exc)})}\n\n"

    @router.post("/ai/ask", tags=tags, dependencies=[_USE])
    async def ask(
        request: AskRequest,
        access_token: str | None = Depends(delegated_token),  # noqa: B008
        session_id: str | None = Depends(_session_id),  # noqa: B008
    ):
        async def sse_stream():
            try:
                async for chunk in aiom.ask(
                    request.prompt,
                    request.messages,
                    context=request.context,
                    extra_system_prompts=WEB_UI_SYSTEM_PROMPTS,
                    model=request.model,
                    access_token=access_token,
                    session_id=session_id,
                ):
                    yield _sse(chunk)
            except Exception as exc:
                yield _error(exc)

        return StreamingResponse(sse_stream(), media_type="text/event-stream")

    @router.post("/ai/config_analysis", tags=tags, dependencies=[_USE])
    async def config_analysis(
        request: ConfigAnalysisRequest,
        access_token: str | None = Depends(delegated_token),  # noqa: B008
        session_id: str | None = Depends(_session_id),  # noqa: B008
    ):
        """Analyse a config diff with a focused task-specific prompt.

        Streams an SSE response identical in format to /ai/ask/.
        """
        if not request.diff or not request.diff.strip():
            raise HTTPException(status_code=422, detail="diff must not be empty")

        # Build a brief context string from optional metadata
        context_parts = []
        if request.node_hostname:
            context_parts.append(f"Device: {request.node_hostname}")
        if request.snap_a_hash and request.snap_b_hash:
            a = request.snap_a_hash[:10]
            b = request.snap_b_hash[:10]
            ts_a = f" ({request.snap_a_timestamp})" if request.snap_a_timestamp else ""
            ts_b = f" ({request.snap_b_timestamp})" if request.snap_b_timestamp else ""
            context_parts.append(f"Change: {a}{ts_a} → {b}{ts_b}")
        context = "\n".join(context_parts)

        async def sse_stream():
            try:
                async for chunk in aiom.analyze_config_diff(
                    request.task,
                    request.diff,
                    context,
                    model=request.model,
                    access_token=access_token,
                    session_id=session_id,
                ):
                    yield _sse(chunk)
            except Exception as exc:
                yield _error(exc)

        return StreamingResponse(sse_stream(), media_type="text/event-stream")

    return router
