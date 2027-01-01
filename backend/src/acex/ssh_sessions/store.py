"""The sessions that end in the session proxy, and the lines typed in them."""

import logging
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from acex.models.ssh_session import SshSessionCommandRow, SshSessionRow
from acex.ssh_sessions.errors import SshSessionError
from acex_devkit.models.ssh_session import (
    SshSessionCommand,
    SshSessionCommands,
    SshSessionInfo,
    SshSessionList,
    SshSessionRecord,
)
from sqlalchemy import delete, update
from sqlmodel import func, select

logger = logging.getLogger("acex.ssh_sessions")

#: How seldom the records of old sessions are removed, in seconds.
PURGE_EVERY = 3600.0


def utc(moment: datetime) -> datetime:
    """A moment as the database gave it: SQLite returns it without a zone, and it was written in UTC."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _info(row: SshSessionRow) -> SshSessionInfo:
    return SshSessionInfo(
        session_id=row.id,
        actor=row.actor,
        node_id=row.node_id,
        hostname=row.hostname,
        agent_id=row.agent_id,
        target=row.target,
        mode=row.mode,
        opened_at=utc(row.opened_at),
        expires_at=utc(row.expires_at),
        attached_at=utc(row.attached_at) if row.attached_at else None,
        closed_at=utc(row.closed_at) if row.closed_at else None,
        close_reason=row.close_reason,
        commands=row.commands,
    )


class SshSessionStore:
    """What is kept of a session through the proxy: that it exists, who it is for, whether the proxy has taken it, and
    what was typed in it. Taking a session is done once, by one call that the database settles, so that two proxies or
    two calls never both get the login."""

    def __init__(self, db):
        self.db = db
        self._purged_at = 0.0
        self._lock = threading.Lock()

    @contextmanager
    def _session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def create(
        self,
        session_id: str,
        actor: str,
        node_id: int,
        hostname: str,
        agent_id: str,
        target: str,
        mode: str,
        expires_at: datetime,
    ) -> SshSessionInfo:
        with self._session() as session:
            row = SshSessionRow(
                id=session_id,
                actor=actor,
                node_id=node_id,
                hostname=hostname,
                agent_id=agent_id,
                target=target,
                mode=mode,
                expires_at=expires_at,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return _info(row)

    def get(self, session_id: str) -> SshSessionInfo:
        with self._session() as session:
            return _info(self._row(session, session_id))

    def take(self, session_id: str, now: datetime | None = None) -> SshSessionInfo:
        """Mark the session as taken by the proxy, and return it. Refused, with why, when it does not exist, has ended,
        was taken before or is past its time. The marking is one statement that holds only while the session is still
        free, so of two that ask at once one gets it."""
        now = now or datetime.now(UTC)
        with self._session() as session:
            row = self._row(session, session_id)
            self._require_free(row, now)
            taken = session.execute(
                update(SshSessionRow)
                .where(
                    SshSessionRow.id == session_id,
                    SshSessionRow.attached_at.is_(None),
                    SshSessionRow.closed_at.is_(None),
                )
                .values(attached_at=now)
            ).rowcount
            session.commit()
            if taken != 1:
                raise SshSessionError(409, "The session was taken by another call a moment ago")
            session.refresh(row)
            return _info(row)

    def check_free(self, session_id: str, now: datetime | None = None) -> SshSessionInfo:
        """The session, when it can still be taken: what is asked before the login is fetched, so that a refused call
        never fetches one."""
        now = now or datetime.now(UTC)
        with self._session() as session:
            row = self._row(session, session_id)
            self._require_free(row, now)
            return _info(row)

    def record(self, session_id: str, records: list[SshSessionRecord]) -> int:
        """Store the lines, each once by its number, and return how far the numbers are stored from 1 without a gap.
        A line that is stored already is kept as it was: the proxy may send a batch again when it did not hear the
        answer."""
        with self._session() as session:
            row = self._row(session, session_id)
            if row.attached_at is None:
                raise SshSessionError(409, "The session has not been taken, so nothing was typed in it")
            have = set(
                session.exec(
                    select(SshSessionCommandRow.seq).where(
                        SshSessionCommandRow.session_id == session_id,
                        SshSessionCommandRow.seq.in_([r.seq for r in records]),
                    )
                ).all()
            )
            added = 0
            for record in records:
                if record.seq in have:
                    continue
                have.add(record.seq)
                session.add(SshSessionCommandRow(session_id=session_id, seq=record.seq, at=record.at, line=record.line))
                added += 1
            if added:
                session.flush()
                row.commands = session.exec(
                    select(func.count())
                    .select_from(SshSessionCommandRow)
                    .where(SshSessionCommandRow.session_id == session_id)
                ).one()
            session.commit()
            return self._stored_up_to(session, session_id)

    def close(self, session_id: str, reason: str, now: datetime | None = None) -> tuple[SshSessionInfo, bool]:
        """End the session. Returns it, and whether this call ended it: a session that was closed already is left as it
        was."""
        now = now or datetime.now(UTC)
        with self._session() as session:
            row = self._row(session, session_id)
            closed = session.execute(
                update(SshSessionRow)
                .where(SshSessionRow.id == session_id, SshSessionRow.closed_at.is_(None))
                .values(closed_at=now, close_reason=reason)
            ).rowcount
            session.commit()
            session.refresh(row)
            return _info(row), closed == 1

    def list(
        self,
        actor: str | None = None,
        node_id: int | None = None,
        since: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> SshSessionList:
        where = []
        if actor:
            where.append(SshSessionRow.actor == actor)
        if node_id is not None:
            where.append(SshSessionRow.node_id == node_id)
        if since:
            where.append(SshSessionRow.opened_at >= since)
        with self._session() as session:
            total = session.exec(select(func.count()).select_from(SshSessionRow).where(*where)).one()
            rows = session.exec(
                select(SshSessionRow)
                .where(*where)
                .order_by(SshSessionRow.opened_at.desc(), SshSessionRow.id)
                .offset(offset)
                .limit(limit)
            ).all()
            return SshSessionList(items=[_info(r) for r in rows], total=total)

    def commands(self, session_id: str, after: int = 0, limit: int = 500) -> SshSessionCommands:
        with self._session() as session:
            self._row(session, session_id)
            where = [SshSessionCommandRow.session_id == session_id, SshSessionCommandRow.seq > after]
            total = session.exec(select(func.count()).select_from(SshSessionCommandRow).where(*where)).one()
            rows = session.exec(
                select(SshSessionCommandRow).where(*where).order_by(SshSessionCommandRow.seq).limit(limit)
            ).all()
            return SshSessionCommands(
                session_id=session_id,
                items=[SshSessionCommand(seq=r.seq, at=utc(r.at), line=r.line) for r in rows],
                total=total,
            )

    def purge(self, retention_days: int, now: datetime | None = None) -> int:
        """Remove the sessions opened before the retention, with their lines. Returns how many sessions went."""
        cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
        with self._session() as session:
            old = session.exec(select(SshSessionRow.id).where(SshSessionRow.opened_at < cutoff)).all()
            if not old:
                return 0
            session.execute(delete(SshSessionCommandRow).where(SshSessionCommandRow.session_id.in_(old)))
            session.execute(delete(SshSessionRow).where(SshSessionRow.id.in_(old)))
            session.commit()
            return len(old)

    def purge_now_and_then(self, retention_days: int, clock: float) -> None:
        """Purge at most once in PURGE_EVERY seconds, from whichever call comes. `clock` is a monotonic time."""
        with self._lock:
            if clock - self._purged_at < PURGE_EVERY and self._purged_at:
                return
            self._purged_at = clock
        try:
            removed = self.purge(retention_days)
        except Exception:
            logger.exception("[ssh] old sessions could not be removed")
            return
        if removed:
            logger.info(f"[ssh] removed {removed} sessions and their lines, older than {retention_days} days")

    @staticmethod
    def _row(session, session_id: str) -> SshSessionRow:
        row = session.get(SshSessionRow, session_id)
        if row is None:
            raise SshSessionError(404, "There is no such session")
        return row

    @staticmethod
    def _require_free(row: SshSessionRow, now: datetime) -> None:
        if row.closed_at is not None:
            raise SshSessionError(409, "The session has ended")
        if row.attached_at is not None:
            raise SshSessionError(409, "The session was taken already, and is taken once")
        if utc(row.expires_at) <= now:
            raise SshSessionError(410, "The session has expired")

    @staticmethod
    def _stored_up_to(session, session_id: str) -> int:
        seqs = session.exec(
            select(SshSessionCommandRow.seq)
            .where(SshSessionCommandRow.session_id == session_id)
            .order_by(SshSessionCommandRow.seq)
        ).all()
        upto = 0
        for seq in seqs:
            if seq != upto + 1:
                break
            upto = seq
        return upto
