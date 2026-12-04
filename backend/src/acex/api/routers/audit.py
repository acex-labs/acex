from datetime import datetime

from acex.api import auth as _auth
from acex.audit import AuditLog
from acex.constants import BASE_URL
from acex_devkit.models.audit import AuditList
from fastapi import APIRouter, Depends, Query

_READ = Depends(_auth.require_permission("audit.read"))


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
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ):
        """Who did what, the latest first. `action` matches from the start ("job." for every job action); `since` and
        `until` bound the time; `q` searches the summary and the subject's name."""
        return audit.query(
            actor=actor,
            action=action,
            subject_type=subject_type,
            subject_id=subject_id,
            since=since,
            until=until,
            q=q,
            limit=limit,
            offset=offset,
        )

    return router
