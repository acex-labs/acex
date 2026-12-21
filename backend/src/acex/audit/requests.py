import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from acex import permissions
from acex.audit.audit_log import CHANGING, RECORDED
from acex.constants import BASE_URL
from acex.models.audit import AuditEvent
from acex.settings.audit import AuditSettings
from acex_devkit.models.audit import AuditTrailEvent
from sqlmodel import delete

logger = logging.getLogger("acex.audit.recorder")
#: The lines of the log target are written here.
request_log = logging.getLogger("acex.audit.requests")

SESSION_HEADER = "x-acex-session"
#: What the web interface calls for the audit's own sake: it asks about and sends its click trail, and asks whether to
#: show the usage statistics. Not recorded, since they would be in every session without anyone having done anything.
NOT_RECORDED = frozenset({f"{BASE_URL}/audit/trail", f"{BASE_URL}/audit/usage/access"})
#: A session id is made by a program, so a value that is not one is dropped instead of kept.
_SESSION_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def session_id_from(text: str | None) -> str | None:
    """The session id the header carried, or None when there was none or it is not one."""
    return text if text and _SESSION_ID.match(text) else None


#: How many calls wait to be written. A call that finds the queue full is not recorded, and the log says so.
QUEUE_SIZE = 10_000
BATCH_SIZE = 500
PURGE_EVERY = 3600.0
_FULL_LOGGED_EVERY = 60.0


@dataclass
class RequestRecord:
    at: datetime
    #: Written as the settings say, or None.
    user_id: str | None
    method: str | None
    #: The route as it is declared, `/api/v1/nodes/{id}`, so that calls on different nodes are the same route. For a
    #: step of the click trail, the path of the page.
    route: str
    #: The ids that were in the path. Never the query, the headers or the bodies.
    path_params: dict[str, str] = field(default_factory=dict)
    status: int | None = 0
    session_id: str | None = None
    #: The client the call came through, as the token's `azp` names it.
    client: str | None = None
    #: The last of the calls this one stands for, and how many they were: more than one only for reads that were joined.
    last_at: datetime | None = None
    count: int = 1
    #: A read that may be joined with the same reads that follow it. Not written anywhere.
    collapsible: bool = False
    #: "call", or a step of the click trail: "page", "click" or "error".
    kind: str = "call"
    #: What was clicked, or what the error said.
    label: str | None = None

    def __post_init__(self):
        if self.last_at is None:
            self.last_at = self.at


class AuditTarget(Protocol):
    """Where recorded calls are written. `write` may block; it is run in a thread."""

    def write(self, records: list[RequestRecord]) -> None: ...


class DatabaseTarget:
    """The audit log's table in the ACEX database."""

    def __init__(self, db, retention_days: int):
        self.db = db
        self.retention = timedelta(days=retention_days)

    def write(self, records: list[RequestRecord]) -> None:
        session = next(self.db.get_session())
        try:
            session.add_all(
                AuditEvent(
                    at=r.at,
                    actor=r.user_id or "unknown",
                    action=f"api.{r.method.lower()}" if r.kind == "call" else f"ui.{r.kind}",
                    summary=f"{r.method} {r.route} {r.status}"
                    if r.kind == "call"
                    else f"{r.kind}: {r.label or r.route}",
                    subject_label=r.label,
                    method=r.method,
                    route=r.route,
                    path_params=json.dumps(r.path_params) if r.path_params else None,
                    status=r.status,
                    session_id=r.session_id,
                    client=r.client,
                    last_at=r.last_at,
                    count=r.count,
                )
                for r in records
            )
            session.commit()
        finally:
            session.close()

    def purge(self, now: datetime | None = None) -> int:
        """Remove the calls and the click trail older than the retention. The entries of actions are never touched."""
        cutoff = (now or datetime.now(UTC)) - self.retention
        session = next(self.db.get_session())
        try:
            removed = session.exec(delete(AuditEvent).where(RECORDED, AuditEvent.at < cutoff))
            session.commit()
            return removed.rowcount or 0
        finally:
            session.close()


class LogTarget:
    """One JSON line for each call, in the log `acex.audit.requests`."""

    def write(self, records: list[RequestRecord]) -> None:
        for r in records:
            entry = asdict(r)
            del entry["collapsible"]
            request_log.info(json.dumps(entry, default=datetime.isoformat, separators=(",", ":")))


def pseudonym(key: str, subject: str) -> str:
    """The same subject always gives the same id, and the subject cannot be found from the id without the key."""
    return "u-" + hmac.new(key.encode(), subject.encode(), hashlib.sha256).hexdigest()[:20]


class ReadCollapser:
    def __init__(self, seconds: int):
        self.seconds = seconds
        self.held: dict[tuple, RequestRecord] = {}

    @staticmethod
    def _key(r: RequestRecord) -> tuple:
        return (r.user_id, r.client, r.session_id, r.method, r.route, tuple(sorted(r.path_params.items())), r.status)

    def add(self, record: RequestRecord) -> list[RequestRecord]:
        """Take a record. Returns what is ready to be written: the record itself when it cannot be joined, and what has
        been open for long enough."""
        if not record.collapsible or self.seconds == 0:
            return [record]
        ready = self.expired(record.at)
        held = self.held.get(self._key(record))
        if held is None:
            self.held[self._key(record)] = record
        else:
            held.count += 1
            held.last_at = record.last_at
        return ready

    def expired(self, now: datetime) -> list[RequestRecord]:
        due = [k for k, r in self.held.items() if now - r.at >= timedelta(seconds=self.seconds)]
        return [self.held.pop(k) for k in due]

    def everything(self) -> list[RequestRecord]:
        ready, self.held = list(self.held.values()), {}
        return ready


class RequestRecorder:
    def __init__(self, settings: AuditSettings, db):
        self.settings = settings
        self.collapser = ReadCollapser(settings.collapse_seconds)
        #: How often a record that has been open for long enough is looked for. Nothing to look for without joining.
        self.tick = min(5.0, float(settings.collapse_seconds)) or None
        self.queue: asyncio.Queue[RequestRecord | None] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.targets: list[AuditTarget] = []
        self.database: DatabaseTarget | None = None
        if settings.database.enabled:
            self.database = DatabaseTarget(db, settings.database.retention_days)
            self.targets.append(self.database)
        if settings.log.enabled:
            self.targets.append(LogTarget())
        self._writer: asyncio.Task | None = None
        self._purger: asyncio.Task | None = None
        self._full_logged = float("-inf")
        self._sensitive: dict[int, bool] = {}

    @property
    def enabled(self) -> bool:
        return self.settings.changes or self.settings.reads or self.settings.clicks

    def add_target(self, target: AuditTarget) -> None:
        """Add a target written in code, next to the ones the settings switch on."""
        self.targets.append(target)

    def check(self) -> None:
        """Refuse to start on settings that would record nothing, or record people the installation did not choose to
        write down: it is better to stop at the start than to find out from an empty log."""
        if not self.enabled:
            return
        if not self.targets:
            raise ValueError(
                "Recording is on (ACEX_AUDIT_CHANGES, ACEX_AUDIT_READS or ACEX_AUDIT_CLICKS) but nothing says where to "
                "keep what is recorded. "
                "Set ACEX_AUDIT_DATABASE_ENABLED or ACEX_AUDIT_LOG_ENABLED, or add a target in code with "
                "add_audit_target()."
            )
        if self.settings.user_id == "pseudonym" and self.settings.pseudonym_key is None:
            raise ValueError(
                "ACEX_AUDIT_USER_ID is pseudonym, which needs ACEX_AUDIT_PSEUDONYM_KEY. Set the key, or choose "
                "ACEX_AUDIT_USER_ID=name or none."
            )

    def user_id_of(self, claims: dict) -> str | None:
        mode = self.settings.user_id
        if mode == "none":
            return None
        if mode == "name":
            return claims.get("preferred_username") or claims.get("sub") or "anonymous"
        return pseudonym(self.settings.pseudonym_key.get_secret_value(), str(claims.get("sub") or "anonymous"))

    def note(self, scope: dict, status: int) -> None:
        """Record a call that was answered, if it is one the settings ask for. `scope` is the request's: it holds the
        caller (put there by the authentication of the API), the route that matched and the ids in the path."""
        user = (scope.get("state") or {}).get("user")
        route = scope.get("route")
        # No caller, no record: a path that is open, a token that was refused, a route that is not there.
        if user is None or route is None or route.path in NOT_RECORDED:
            return
        if user.get("azp") in self.settings.exclude_clients:
            return
        method = scope["method"]
        as_change = self.settings.changes and (method in CHANGING or self._reads_something_sensitive(route))
        as_read = not as_change and self.settings.reads and method == "GET"
        if not (as_change or as_read):
            return
        session = None
        for name, value in scope.get("headers", []):
            if name == SESSION_HEADER.encode():
                session = session_id_from(value.decode("latin-1"))
                break
        record = RequestRecord(
            at=datetime.now(UTC),
            user_id=self.user_id_of(user),
            method=method,
            route=route.path,
            path_params={k: str(v) for k, v in (scope.get("path_params") or {}).items()},
            status=status,
            session_id=session,
            client=user.get("azp"),
            collapsible=as_read,
        )
        self._enqueue(record)

    def note_trail(self, claims: dict, session_id: str, events: list[AuditTrailEvent]) -> None:
        """Record steps of the click trail that the web interface sent."""
        if claims.get("azp") in self.settings.exclude_clients:
            return
        now = datetime.now(UTC)
        user_id = self.user_id_of(claims)
        for event in events:
            self._enqueue(
                RequestRecord(
                    at=now - timedelta(milliseconds=event.age_ms),
                    user_id=user_id,
                    method=None,
                    route=event.path,
                    status=None,
                    session_id=session_id,
                    client=claims.get("azp"),
                    kind=event.kind,
                    label=event.label,
                )
            )

    def _enqueue(self, record: RequestRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except asyncio.QueueFull:
            if time.monotonic() - self._full_logged >= _FULL_LOGGED_EVERY:
                self._full_logged = time.monotonic()
                logger.error("The audit queue is full: calls are not recorded until the targets catch up")

    def _reads_something_sensitive(self, route) -> bool:
        """A read that hands out a login, or the like, is recorded as a change is: it is what the audit is for."""
        key = id(route)
        if key not in self._sensitive:
            self._sensitive[key] = any(
                permissions.PERMISSIONS[name].sensitive for name in _permissions_of(getattr(route, "dependant", None))
            )
        return self._sensitive[key]

    def start(self) -> None:
        self._writer = asyncio.create_task(self._write_loop())
        if self.database is not None:
            self._purger = asyncio.create_task(self._purge_loop())

    async def stop(self) -> None:
        """Write what is waiting, then stop."""
        if self._purger is not None:
            self._purger.cancel()
        if self._writer is not None:
            await self.queue.put(None)
            await self._writer

    async def _write_loop(self) -> None:
        done = False
        while not done:
            taken: list[RequestRecord | None] = []
            try:
                taken.append(await asyncio.wait_for(self.queue.get(), timeout=self.tick))
                while len(taken) < BATCH_SIZE and not self.queue.empty():
                    taken.append(self.queue.get_nowait())
            except TimeoutError:
                pass
            ready: list[RequestRecord] = []
            for item in taken:
                if item is None:
                    done = True
                else:
                    ready += self.collapser.add(item)
            ready += self.collapser.expired(datetime.now(UTC))
            if done:
                ready += self.collapser.everything()
            if ready:
                await asyncio.to_thread(self._write, ready)

    def _write(self, batch: list[RequestRecord]) -> None:
        for target in self.targets:
            try:
                target.write(batch)
            except Exception:
                logger.exception("An audit target failed; %d calls were not written to it", len(batch))

    async def _purge_loop(self) -> None:
        while True:
            try:
                removed = await asyncio.to_thread(self.database.purge)
                if removed:
                    logger.info("Removed %d recorded calls older than the retention", removed)
            except Exception:
                logger.exception("Removing old calls from the audit log failed")
            await asyncio.sleep(PURGE_EVERY)


def _permissions_of(dependant) -> list[str]:
    """The permissions a route asks for, however deep in its dependencies."""
    found: list[str] = []
    for sub in getattr(dependant, "dependencies", []):
        name = getattr(sub.call, "permission", None)
        if name:
            found.append(name)
        found.extend(_permissions_of(sub))
    return found


class AuditMiddleware:
    """Hands every answered call to the recorder. Written as plain ASGI so that it never touches a body."""

    def __init__(self, app, recorder: RequestRecorder):
        self.app = app
        self.recorder = recorder

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        answered: dict[str, int] = {}

        async def send_and_note_status(message):
            if message["type"] == "http.response.start":
                answered["status"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_and_note_status)
        except Exception:
            self._note(scope, answered.get("status", 500))
            raise
        if "status" in answered:
            self._note(scope, answered["status"])

    def _note(self, scope, status: int) -> None:
        try:
            self.recorder.note(scope, status)
        except Exception:
            logger.exception("A call could not be noted for the audit log")
