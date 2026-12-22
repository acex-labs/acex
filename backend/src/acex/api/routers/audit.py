from datetime import UTC, datetime, timedelta
from typing import Literal

from acex.api import auth as _auth
from acex.audit import AuditLog
from acex.audit.requests import SESSION_HEADER, session_id_from
from acex.constants import BASE_URL
from acex_devkit.models.audit import (
    AuditList,
    AuditSessionList,
    AuditTrailBatch,
    AuditTrailSettings,
    AuditUsage,
    AuditUsageAccess,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request

_TRAIL = Depends(_auth.require_permission("audit.trail.write"))

_READ = Depends(_auth.require_permission("audit.read"))
_READ_SESSION = Depends(_auth.require_permission("audit.sessions.read"))


def _in_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/audit", tags=["Audit"])
    audit: AuditLog = automation_engine.audit

    @router.get("", response_model=AuditList, dependencies=[_READ])
    def query(
        actor: str | None = None,
        action: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        q: str | None = None,
        kind: Literal["events", "calls", "trail", "all"] | None = None,
        route: str | None = None,
        method: str | None = None,
        status: int | None = None,
        session_id: str | None = None,
        client: str | None = None,
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        """Who did what, the latest first. `action` matches from the start ("job." for every job action); `since` and
        `until` bound the time; `q` searches the summary and the subject's name.

        The log holds the entries of actions (jobs, vulnerabilities) and, when the installation records them, the calls
        made to the API and the click trail of the web interface. `kind` chooses: `events`, `calls`, `trail` or `all`.
        Without it the page holds the entries; `method` or `status` makes it the calls, and `route` (matches from the
        start) or `session_id` the calls and the trail. A call has its method, its `route` as declared
        (`/api/v1/nodes/{id}`) and the ids of the path, and a read that was repeated is one row with its `count`.
        `client` keeps what came through one client, as the token's `azp` names it, such as the AI assistant."""
        return audit.query(
            actor=actor,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            since=since,
            until=until,
            q=q,
            kind=kind,
            route=route,
            method=method,
            status=status,
            session_id=session_id,
            client=client,
            limit=limit,
            offset=offset,
        )

    @router.get("/sessions/{session_id}", response_model=AuditSessionList, dependencies=[_READ_SESSION])
    def session(
        session_id: str,
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        """What one session did, the first first: its calls and its click trail, to follow what led up to a problem
        someone reports with its session id. It does not say who it was."""
        return audit.session_calls(session_id, limit=limit, offset=offset)

    @router.get("/trail", response_model=AuditTrailSettings, dependencies=[_auth.ANY_TOKEN])
    def trail_settings():
        """Whether this installation records the click trail of the web interface (`ACEX_AUDIT_CLICKS`)."""
        return AuditTrailSettings(enabled=automation_engine.audit_requests.settings.clicks)

    @router.post("/trail", status_code=204, dependencies=[_TRAIL])
    async def add_to_trail(
        batch: AuditTrailBatch,
        request: Request,
        user: dict = Depends(_auth.get_current_user),  # noqa: B008
    ):
        """Add steps to the click trail of the caller's session, named by the header `X-ACEX-Session`."""
        recorder = automation_engine.audit_requests
        if not recorder.settings.clicks:
            raise HTTPException(status_code=404, detail="This installation does not record a click trail")
        session_id = session_id_from(request.headers.get(SESSION_HEADER))
        if session_id is None:
            raise HTTPException(status_code=400, detail="The click trail needs a session id in X-ACEX-Session")
        recorder.note_trail(user, session_id, batch.events)

    @router.get("/usage", response_model=AuditUsage, dependencies=[_READ])
    def usage(since: datetime | None = None, until: datetime | None = None):
        """How much ACEX was used: active users per day and week, the most visited pages and the most used functions,
        in UTC and without who. The last 30 days unless `since` and `until` say otherwise, at most a year. It needs the
        database target; pages need the click trail and functions the recording of changes."""
        settings = automation_engine.audit_requests.settings
        if not settings.database.enabled:
            raise HTTPException(
                status_code=404, detail="Usage statistics need the database target (ACEX_AUDIT_DATABASE_ENABLED)"
            )
        until = _in_utc(until) if until else datetime.now(UTC)
        since = _in_utc(since) if since else until - timedelta(days=30)
        if not timedelta(0) < until - since <= timedelta(days=366):
            raise HTTPException(status_code=422, detail="`since` must be before `until`, by at most a year")
        return AuditUsage(
            since=since,
            until=until,
            changes=settings.changes,
            clicks=settings.clicks,
            users_counted=settings.user_id != "none",
            **audit.usage(since, until),
        )

    @router.get("/usage/access", response_model=AuditUsageAccess, dependencies=[_auth.ANY_TOKEN])
    def usage_access(may_read: bool = Depends(_auth.holds_permission("audit.read"))):  # noqa: B008
        """Whether there are usage statistics for the caller, for the web interface to decide whether to show them."""
        return AuditUsageAccess(available=may_read and automation_engine.audit_requests.settings.database.enabled)

    return router
