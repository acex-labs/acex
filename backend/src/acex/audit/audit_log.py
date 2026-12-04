from datetime import date, datetime

from acex.models.audit import AuditChange, AuditEvent
from acex_devkit.models.audit import AuditEventResponse, AuditList
from sqlalchemy import or_
from sqlmodel import func, select

#: The actor of what ACEX does by itself.
SYSTEM = "system"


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
        before and after."""
        session.add(
            AuditEvent(
                actor=actor,
                action=action,
                summary=summary,
                subject_type=subject_type,
                subject_id=None if subject_id is None else str(subject_id),
                subject_label=subject_label,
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
        limit: int = 100,
        offset: int = 0,
    ) -> AuditList:
        """A page of entries, the latest first. `action` matches from the start, so "job." is every job action; `q`
        is a case-insensitive contains on the summary and the subject's name."""
        where = []
        if actor:
            where.append(AuditEvent.actor == actor)
        if action:
            where.append(AuditEvent.action.startswith(action))
        if subject_type:
            where.append(AuditEvent.subject_type == subject_type)
        if subject_id:
            where.append(AuditEvent.subject_id == subject_id)
        if since:
            where.append(AuditEvent.at >= since)
        if until:
            where.append(AuditEvent.at < until)
        text = (q or "").strip()
        if text:
            where.append(or_(AuditEvent.summary.ilike(f"%{text}%"), AuditEvent.subject_label.ilike(f"%{text}%")))
        session = next(self.db.get_session())
        try:
            total = session.exec(select(func.count()).select_from(AuditEvent).where(*where)).one()
            rows = session.exec(
                select(AuditEvent).where(*where).order_by(AuditEvent.id.desc()).offset(offset).limit(limit)
            ).all()
            return AuditList(items=[self.response(e) for e in rows], total=total, limit=limit, offset=offset)
        finally:
            session.close()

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
        )

    @staticmethod
    def text(value) -> str | None:
        if value is None:
            return None
        return value.isoformat() if isinstance(value, date) else str(value)
