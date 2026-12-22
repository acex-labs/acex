import json
import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from acex.models.audit import AuditChange, AuditEvent
from acex.models.authorship import CLIENT
from acex_devkit.models.audit import (
    AuditActiveUsers,
    AuditEventResponse,
    AuditFunctionUse,
    AuditList,
    AuditPageViews,
    AuditSessionEntry,
    AuditSessionList,
)
from sqlalchemy import and_, or_
from sqlmodel import func, select

#: The actor of what ACEX does by itself.
SYSTEM = "system"
#: The methods of a call that changes or runs something.
CHANGING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: A part of a page's path that names one object: a number, a UUID or another long run of hex digits.
_ID_IN_PATH = re.compile(r"(?<=/)(?:\d+|[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|[0-9a-fA-F]{16,})(?=/|$)")

#: The rows of the click trail, and every row that was recorded rather than written with an action: a call to the API
#: or a step of the trail. The retention removes the recorded ones.
TRAIL = AuditEvent.action.startswith("ui.")
RECORDED = or_(AuditEvent.method.is_not(None), TRAIL)
_KINDS = {
    "events": and_(AuditEvent.method.is_(None), ~TRAIL),
    "calls": AuditEvent.method.is_not(None),
    "trail": TRAIL,
    "recorded": RECORDED,
}


class AuditLog:
    """Who did what. What is audited is chosen where it is done: the manager that carries out an action records it
    in the session the action is written in, so an action is never kept without its entry, nor an entry without its
    action. Entries are only added; nothing here changes or removes them."""

    def __init__(self, db):
        self.db = db

    def record(
        self,
        session,
        actor: str,
        action: str,
        summary: str,
        *,
        subject_type: str | None = None,
        subject_id=None,
        subject_label: str | None = None,
        changes: dict | None = None,
    ) -> None:
        """Add an entry to the session; it is written when the session commits. `changes` maps a field to its value
        before and after. The client is the one the request being served came through, if any."""
        session.add(
            AuditEvent(
                actor=actor,
                action=action,
                summary=summary,
                subject_type=subject_type,
                subject_id=None if subject_id is None else str(subject_id),
                subject_label=subject_label,
                client=CLIENT.get(),
                changes=[
                    AuditChange(field=field, old_value=self.text(old), new_value=self.text(new))
                    for field, (old, new) in (changes or {}).items()
                ],
            )
        )

    def query(
        self,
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
        limit: int = 100,
        offset: int = 0,
    ) -> AuditList:
        """A page of entries, the latest first. `action` matches from the start, so "job." is every job action; `q`
        is a case-insensitive contains on the summary and the subject's name. `kind` says whether the page holds the
        entries of actions, the recorded calls to the API, the click trail, or all of it. Asked for nothing, it is the
        entries, so that what was recorded does not bury the jobs and vulnerabilities. `method` and `status` make it
        the calls, and `route` or `session_id` the calls and the trail. `route` matches from the start."""
        where = []
        if kind is None:
            if method is not None or status is not None:
                kind = "calls"
            elif route is not None or session_id is not None:
                kind = "recorded"
            else:
                kind = "events"
        if kind != "all":
            where.append(_KINDS[kind])
        if route:
            where.append(AuditEvent.route.startswith(route, autoescape=True))
        if method:
            where.append(AuditEvent.method == method.upper())
        if status is not None:
            where.append(AuditEvent.status == status)
        if session_id:
            where.append(AuditEvent.session_id == session_id)
        if client:
            where.append(AuditEvent.client == client)
        if actor:
            where.append(AuditEvent.actor == actor)
        if action:
            where.append(AuditEvent.action.startswith(action))
        if subject_type:
            where.append(AuditEvent.subject_type == subject_type)
        if subject_id:
            where.append(AuditEvent.subject_id == subject_id)
        if since:
            where.append(or_(AuditEvent.at >= since, AuditEvent.last_at >= since))
        if until:
            where.append(AuditEvent.at < until)
        text = (q or "").strip()
        if text:
            where.append(or_(AuditEvent.summary.ilike(f"%{text}%"), AuditEvent.subject_label.ilike(f"%{text}%")))
        session = next(self.db.get_session())
        try:
            total = session.exec(select(func.count()).select_from(AuditEvent).where(*where)).one()
            rows = session.exec(
                select(AuditEvent)
                .where(*where)
                .order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
                .offset(offset)
                .limit(limit)
            ).all()
            return AuditList(items=[self.response(e) for e in rows], total=total, limit=limit, offset=offset)
        finally:
            session.close()

    def session_calls(self, session_id: str, limit: int = 100, offset: int = 0) -> AuditSessionList:
        """What one session did, the first first, without who did it: its calls and its click trail."""
        where = (RECORDED, AuditEvent.session_id == session_id)
        session = next(self.db.get_session())
        try:
            total = session.exec(select(func.count()).select_from(AuditEvent).where(*where)).one()
            rows = session.exec(
                select(AuditEvent).where(*where).order_by(AuditEvent.at, AuditEvent.id).offset(offset).limit(limit)
            ).all()
            return AuditSessionList(
                items=[
                    AuditSessionEntry(
                        at=e.at,
                        kind="call" if e.method else e.action.removeprefix("ui."),
                        label=None if e.method else e.subject_label,
                        last_at=e.last_at,
                        count=e.count or 1,
                        method=e.method,
                        route=e.route,
                        path_params=json.loads(e.path_params) if e.path_params else {},
                        status=e.status,
                    )
                    for e in rows
                ],
                total=total,
                limit=limit,
                offset=offset,
            )
        finally:
            session.close()

    def usage(self, since: datetime, until: datetime, top: int = 20) -> dict:
        """Active users per day and week, and the most visited pages and most used functions, from page views and from
        calls that change or run something and succeeded."""
        in_period = (AuditEvent.at >= since, AuditEvent.at < until)
        views = (*in_period, AuditEvent.action == "ui.page")
        uses = (*in_period, AuditEvent.method.in_(CHANGING), AuditEvent.status < 400)
        session = next(self.db.get_session())
        try:
            who = session.exec(
                select(AuditEvent.at, AuditEvent.actor).where(
                    or_(and_(*views), and_(*uses)), AuditEvent.actor != "unknown"
                )
            ).all()
            pages = Counter()
            for path, count in session.exec(
                select(AuditEvent.route, func.count()).where(*views).group_by(AuditEvent.route)
            ).all():
                pages[_ID_IN_PATH.sub("{id}", path)] += count
            functions = session.exec(
                select(AuditEvent.method, AuditEvent.route, func.count())
                .where(*uses)
                .group_by(AuditEvent.method, AuditEvent.route)
                .order_by(func.count().desc(), AuditEvent.route, AuditEvent.method)
                .limit(top)
            ).all()
        finally:
            session.close()

        first, last = self._day(since), self._day(until - timedelta(microseconds=1))
        per_day = {first + timedelta(days=n): set() for n in range((last - first).days + 1)}
        per_week = {day - timedelta(days=day.weekday()): set() for day in per_day}
        for at, actor in who:
            day = self._day(at)
            per_day[day].add(actor)
            per_week[day - timedelta(days=day.weekday())].add(actor)
        return {
            "users_per_day": [AuditActiveUsers(start=d, users=len(u)) for d, u in per_day.items()],
            "users_per_week": [AuditActiveUsers(start=d, users=len(u)) for d, u in per_week.items()],
            "pages": [
                AuditPageViews(page=page, views=count)
                for page, count in sorted(pages.items(), key=lambda item: (-item[1], item[0]))[:top]
            ],
            "functions": [AuditFunctionUse(method=m, route=r, count=c) for m, r, c in functions],
        }

    @staticmethod
    def _day(at: datetime) -> date:
        return (at.astimezone(UTC) if at.tzinfo else at).date()

    def of(self, session, subject_type: str, subject_id) -> list[AuditEventResponse]:
        """Every entry about one subject, the latest first."""
        rows = session.exec(
            select(AuditEvent)
            .where(AuditEvent.subject_type == subject_type, AuditEvent.subject_id == str(subject_id))
            .order_by(AuditEvent.id.desc())
        ).all()
        return [self.response(e) for e in rows]

    @staticmethod
    def response(event: AuditEvent) -> AuditEventResponse:
        return AuditEventResponse(
            id=event.id,
            at=event.at,
            actor=event.actor,
            action=event.action,
            subject_type=event.subject_type,
            subject_id=event.subject_id,
            subject_label=event.subject_label,
            summary=event.summary,
            changes={c.field: [c.old_value, c.new_value] for c in event.changes},
            method=event.method,
            route=event.route,
            path_params=json.loads(event.path_params) if event.path_params else None,
            status=event.status,
            session_id=event.session_id,
            last_at=event.last_at,
            count=event.count,
            client=event.client,
        )

    @staticmethod
    def text(value) -> str | None:
        if value is None:
            return None
        return value.isoformat() if isinstance(value, date) else str(value)
