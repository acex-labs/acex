from datetime import UTC, date, datetime

from acex.audit import SYSTEM, AuditLog
from acex.cve.applicability import Applicability, CveInventory
from acex.cve.store import CveStore
from acex.models.cve import Cve, CveManualTarget, CveState, CveSyncState
from acex_devkit.models.cpe import Cpe
from acex_devkit.models.cve import (
    CveApplicability,
    CveAssessment,
    CveCreate,
    CveEventResponse,
    CveList,
    CveListItem,
    CveResponse,
    CveStateResponse,
    CveStateUpdate,
    CveStatus,
    CveTarget,
    CveTargetCreate,
    CveTargetSynced,
)
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, case, func, not_, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import select


class TargetConflict(Exception):
    """CVEs are already fetched for the product."""


class CveManager:
    """CVEs as scans bring them in, worked out against the inventory, and handled by people.

    Applicability is kept on each CVE and worked out again for every CVE when the set of platforms in the inventory
    changes, which is noticed whenever CVEs are read or brought in; nothing else needs to tell this manager that an
    asset was upgraded. Decisions people made are reopened when more assets are affected than when they were made,
    and when their review date has passed.
    """

    #: NVD fields whose change is worth a line in the CVE's history.
    NOTED_FIELDS = ("vuln_status", "cvss_score", "base_severity", "kev_added")
    #: Decisions that hold for the assets affected when they were made, and only while the CVE is not known to be
    #: exploited.
    BOUNDED = (CveAssessment.not_applicable, CveAssessment.risk_accepted, CveAssessment.exception)
    APPLICABILITY_RANK = {CveApplicability.affected: 0, CveApplicability.unknown: 1, CveApplicability.not_applicable: 2}
    SORTS = {
        "applicability": case(APPLICABILITY_RANK, value=Cve.applicability),
        "cvss_score": func.coalesce(Cve.cvss_score, -1),
        "published": Cve.published,
        "last_modified": Cve.last_modified,
        "affected_assets": Cve.affected_assets,
        "cve_id": Cve.cve_id,
        "kev_due": Cve.kev_due,
    }
    #: The order of the backlog, given as sort "backlog": what is overdue first, then what CISA wants fixed soonest,
    #: then the most severe and the most widespread.
    BACKLOG_SORT = "backlog"
    #: Decisions not to act, which land in the backlog once their review date has passed.
    LIVING_WITH = (CveAssessment.risk_accepted, CveAssessment.exception)
    #: The kind of observation that a decision's review date passed.
    REVIEW_PASSED = "review_passed"
    #: Prefix of the sync state key of a CPE product.
    SYNCED = "nvd:"
    #: CVEs worked out together when all are: their configurations are read a batch at a time.
    BATCH = 500

    def __init__(self, db_manager):
        self.db = db_manager
        self.inventory = CveInventory(db_manager)
        self.store = CveStore()
        self.audit = AuditLog(db_manager)

    # --- reading --------------------------------------------------------
    def query(
        self,
        applicability: list[CveApplicability] | None = None,
        status: list[CveStatus] | None = None,
        assessment: list[CveAssessment] | None = None,
        resolved: bool | None = None,
        kev: bool | None = None,
        backlog: bool | None = None,
        q: str | None = None,
        sort: str = "applicability",
        order: str = "asc",
        limit: int = 100,
        offset: int = 0,
    ) -> CveList:
        """A page of CVEs. Every filter narrows the result together with the others; `q` is a case-insensitive
        contains on the CVE ID and description. `backlog` keeps what is to be fixed: CVEs acknowledged for remediation,
        and decisions to live with one whose review date has passed while it still applies. Ties in the sort go by
        severity, the most severe first; sort "backlog" orders the backlog."""
        if sort not in self.SORTS and sort != self.BACKLOG_SORT:
            valid = sorted([*self.SORTS, self.BACKLOG_SORT])
            raise HTTPException(status_code=400, detail=f"Invalid sort field '{sort}'. Valid: {valid}")
        self.reconcile()
        today = datetime.now(UTC).date()
        shared = self.conditions(assessment=assessment, resolved=resolved, kev=kev, q=q, backlog=backlog, today=today)
        by_applicability = self.conditions(applicability=applicability)
        by_status = self.conditions(status=status)
        if sort == self.BACKLOG_SORT:
            ordering = [
                case((self.is_overdue(today), 0), else_=1),
                case((Cve.kev_due.is_(None), 1), else_=0),
                Cve.kev_due.asc(),
                self.SORTS["cvss_score"].desc(),
                Cve.affected_assets.desc(),
                Cve.cve_id.desc(),
            ]
        else:
            key = self.SORTS[sort]
            ordering = [
                key.desc() if order == "desc" else key.asc(),
                self.SORTS["cvss_score"].desc(),
                Cve.cve_id.desc(),
            ]
        where = [*shared, *by_applicability, *by_status]
        session = next(self.db.get_session())
        try:
            total = session.exec(self.joined(func.count()).where(*where)).one()
            rows = session.exec(
                self.joined(Cve, CveState).where(*where).order_by(*ordering).offset(offset).limit(limit)
            ).all()
            per_applicability = dict(
                session.exec(
                    self.joined(Cve.applicability, func.count()).where(*shared, *by_status).group_by(Cve.applicability)
                ).all()
            )
            per_status = dict(
                session.exec(
                    self.joined(CveState.status, func.count())
                    .where(*shared, *by_applicability)
                    .group_by(CveState.status)
                ).all()
            )
            return CveList(
                items=[self.list_item(cve, state) for cve, state in rows],
                total=total,
                limit=limit,
                offset=offset,
                applicability_counts={a: per_applicability.get(a, 0) for a in CveApplicability},
                status_counts={s: per_status.get(s, 0) for s in CveStatus},
            )
        finally:
            session.close()

    #: The severities a node's exposure is counted in.
    EXPOSED_SEVERITIES = ("critical", "high")

    def exposure(self) -> dict[int, dict[str, int]]:
        """Per node, the CVEs that affect one of its assets and are not resolved, by severity, and how many of them
        nobody has triaged yet. A CVE assessed as not concerning us does not count; one whose risk is accepted still
        does, since the node still runs it."""
        assets = self.inventory.read()
        self.reconcile(assets)
        applicability = Applicability(assets)
        exposure: dict[int, dict[str, int]] = {}
        session = next(self.db.get_session())
        try:
            rows = session.exec(
                self.joined(Cve, CveState).where(
                    Cve.applicability == CveApplicability.affected.value,
                    not_(self.is_resolved()),
                    or_(CveState.assessment.is_(None), CveState.assessment != CveAssessment.not_applicable.value),
                )
            ).all()
            for cve, state in rows:
                configurations = self.store.lists(session, cve.id)["configurations"]
                affected = applicability.assets_of(configurations)
                nodes = {a.node_id for a in affected if a.applicability == CveApplicability.affected}
                severity = (cve.base_severity or "").lower()
                for node_id in nodes:
                    counts = exposure.setdefault(node_id, {s: 0 for s in (*self.EXPOSED_SEVERITIES, "untriaged")})
                    if severity in self.EXPOSED_SEVERITIES:
                        counts[severity] += 1
                    if state.status == CveStatus.new.value:
                        counts["untriaged"] += 1
        finally:
            session.close()
        return exposure

    def get(self, id: int) -> CveResponse | None:
        """A CVE in full, with every asset whose platform it names."""
        assets = self.inventory.read()
        self.reconcile(assets)
        session = next(self.db.get_session())
        try:
            cve, state = session.get(Cve, id), session.get(CveState, id)
            if cve is None:
                return None
            lists = self.store.lists(session, id)
            return CveResponse.model_validate(
                {
                    **cve.model_dump(),
                    **lists,
                    "state": CveStateResponse.model_validate(state),
                    "resolved": self.resolved(cve, state),
                    "overdue": self.overdue(state, datetime.now(UTC).date()),
                    "backlog": self.in_backlog(cve, state, datetime.now(UTC).date()),
                    "assets": Applicability(assets).assets_of(lists["configurations"]),
                }
            )
        finally:
            session.close()

    def events(self, id: int) -> list[CveEventResponse] | None:
        """A CVE's history, the latest first: the decisions about it from the audit log, and what ACEX observed."""
        session = next(self.db.get_session())
        try:
            if session.get(Cve, id) is None:
                return None
            decided = [
                CveEventResponse(
                    id=e.id,
                    source="audit",
                    at=e.at,
                    actor=e.actor,
                    kind=e.action,
                    message=e.summary,
                    changes=e.changes,
                )
                for e in self.audit.of(session, "cve", id)
            ]
            return sorted([*decided, *self.store.events(session, id)], key=lambda e: e.at, reverse=True)
        finally:
            session.close()

    def targets(self) -> list[CveTarget]:
        """The platform products CVEs are fetched for, each with when it was last synced: those the inventory runs,
        then those people added. A product added that the inventory comes to run is listed once, as the inventory's;
        it is the person's again if the inventory stops running it."""
        targets = self.inventory.targets()
        session = next(self.db.get_session())
        try:
            known = {t.cpe for t in targets}
            for row in session.exec(select(CveManualTarget).order_by(CveManualTarget.cpe)):
                if row.cpe not in known:
                    targets.append(
                        CveTarget(
                            cpe=row.cpe,
                            source="manual",
                            vendor=Cpe.parse(row.cpe).vendor,
                            added_by=row.created_by,
                            added_at=row.created_at,
                        )
                    )
            keys = [self.SYNCED + t.cpe for t in targets]
            synced = {r.key: r.value for r in session.exec(select(CveSyncState).where(CveSyncState.key.in_(keys)))}
        finally:
            session.close()
        for target in targets:
            if self.SYNCED + target.cpe in synced:
                target.last_synced = datetime.fromisoformat(synced[self.SYNCED + target.cpe])
        return targets

    def add_target(self, payload: CveTargetCreate, actor: str) -> CveTarget:
        """Fetch the CVEs of a product besides those the inventory runs, from the next sync on. Raises
        TargetConflict for one already fetched."""
        if any(t.cpe == payload.cpe for t in self.targets()):
            raise TargetConflict(f"CVEs are already fetched for {payload.cpe}")
        session = next(self.db.get_session())
        try:
            session.add(CveManualTarget(cpe=payload.cpe, created_by=actor))
            session.flush()
            self.audit.record(
                session,
                actor,
                "cve.target.added",
                f"{actor} added {payload.cpe} to the products CVEs are fetched for",
                subject_type="cve_target",
                subject_id=payload.cpe,
                subject_label=payload.cpe,
            )
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            raise TargetConflict(f"CVEs are already fetched for {payload.cpe}") from exc
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return next(t for t in self.targets() if t.cpe == payload.cpe)

    def remove_target(self, cpe: str, actor: str) -> bool:
        """Stop fetching the CVEs of a product a person added; False if no one did. The CVEs already fetched are
        kept. A product the inventory runs cannot be removed, also one a person added before: it follows the
        inventory. `cpe` is read as it is when added, so the spelling it was added with finds it."""
        try:
            cpe = CveTargetCreate(cpe=cpe).cpe
        except ValidationError:
            return False
        if any(t.cpe == cpe for t in self.inventory.targets()):
            return False
        session = next(self.db.get_session())
        try:
            row = session.get(CveManualTarget, cpe)
            if row is None:
                return False
            session.delete(row)
            self.audit.record(
                session,
                actor,
                "cve.target.removed",
                f"{actor} removed {row.cpe} from the products CVEs are fetched for",
                subject_type="cve_target",
                subject_id=row.cpe,
                subject_label=row.cpe,
            )
            session.commit()
            return True
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # --- writing --------------------------------------------------------
    def bulk_create(self, payload: list[CveCreate]) -> list[CveListItem]:
        """Insert or refresh CVEs in one transaction, keyed by their NVD CVE ID, and work out what they affect.
        A refresh never touches what people decided."""
        records = {item.cve_id: item for item in payload}
        if not records:
            return []
        assets = self.inventory.read()
        session = next(self.db.get_session())
        try:
            now = datetime.now(UTC)
            cves = {c.cve_id: c for c in session.exec(select(Cve).where(Cve.cve_id.in_(records))).all()}
            exploited = set()
            for cve_id, item in records.items():
                if cve_id in cves:
                    if self.note_nvd_changes(session, cves[cve_id], item):
                        exploited.add(cve_id)
                    cves[cve_id].updated_at = now
                else:
                    cves[cve_id] = Cve(cve_id=cve_id)
                    session.add(cves[cve_id])
            session.flush()
            self.store.write(session, [(cves[cve_id], item) for cve_id, item in records.items()])
            states = {
                s.cve_id: s
                for s in session.exec(select(CveState).where(CveState.cve_id.in_([c.id for c in cves.values()])))
            }
            for cve in cves.values():
                if cve.id not in states:
                    states[cve.id] = CveState(cve_id=cve.id)
                    session.add(states[cve.id])
            pairs = [(cves[cve_id], states[cves[cve_id].id]) for cve_id in records]
            for cve_id in exploited:
                state = states[cves[cve_id].id]
                if state.status == CveStatus.acknowledged and state.assessment in self.BOUNDED:
                    self.reopen(session, state, "listed by CISA as exploited in the wild")
            self.settle(session, Applicability(assets), now, pairs)
            session.flush()
            # Read before the commit, which expires the rows.
            items = [self.list_item(cve, state) for cve, state in pairs]
            session.commit()
            return items
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def set_state(self, id: int, update: CveStateUpdate, actor: str) -> CveResponse | None:
        """Set what people decided about a CVE, and note it in its history."""
        session = next(self.db.get_session())
        try:
            cve, state = session.get(Cve, id), session.get(CveState, id)
            if cve is None:
                return None
            before = {name: getattr(state, name) for name in CveStateUpdate.model_fields}
            for name in CveStateUpdate.model_fields:
                setattr(state, name, getattr(update, name))
            acknowledged = update.status == CveStatus.acknowledged
            state.assessed_assets = cve.affected_assets if acknowledged else None
            state.updated_by, state.updated_at = actor, datetime.now(UTC)
            changes = {k: (old, getattr(update, k)) for k, old in before.items() if old != getattr(update, k)}
            decided = f" ({update.assessment})" if acknowledged else ""
            self.audit.record(
                session,
                actor,
                "cve.state.set",
                f"{actor} set {cve.cve_id} {update.status}{decided}",
                subject_type="cve",
                subject_id=id,
                subject_label=cve.cve_id,
                changes=changes,
            )
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        return self.get(id)

    def target_synced(self, payload: CveTargetSynced) -> None:
        """Note that a product's CVEs hold NVD's changes up to `synced_at`. A sync that finished later than one
        reported after it is not taken back."""
        key = self.SYNCED + payload.cpe
        session = next(self.db.get_session())
        try:
            stored = session.get(CveSyncState, key)
            if stored is None or datetime.fromisoformat(stored.value) < payload.synced_at:
                session.merge(CveSyncState(key=key, value=payload.synced_at.isoformat(), updated_at=datetime.now(UTC)))
                session.commit()
        finally:
            session.close()

    # --- applicability --------------------------------------------------
    def reconcile(self, assets=None) -> None:
        """Work applicability out again for every CVE if the inventory's platforms changed since it last was, and
        reopen decisions whose review date has passed."""
        applicability = Applicability(self.inventory.read() if assets is None else assets)
        session = next(self.db.get_session())
        try:
            self.settle(session, applicability, datetime.now(UTC))
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def settle(self, session, applicability: Applicability, now: datetime, pairs=()) -> None:
        """Work out what the given CVEs affect; every CVE if the inventory's platforms changed since that was last
        done. Then reopen decisions whose review date has passed."""
        stored = session.get(CveSyncState, "inventory")
        if stored is None or stored.value != applicability.fingerprint:
            ids = session.exec(select(Cve.id).order_by(Cve.id)).all()
            for start in range(0, len(ids), self.BATCH):
                batch = ids[start : start + self.BATCH]
                self.evaluate(session, applicability, self.joined(Cve, CveState).where(Cve.id.in_(batch)), now)
            session.merge(CveSyncState(key="inventory", value=applicability.fingerprint, updated_at=now))
        elif pairs:
            ids = [cve.id for cve, _ in pairs]
            self.evaluate(session, applicability, self.joined(Cve, CveState).where(Cve.id.in_(ids)), now)
        self.expire_reviews(session, now)

    def evaluate(self, session, applicability: Applicability, query, now: datetime) -> None:
        """Work out what each CVE the query reads affects, note what changed, and reopen decisions that no longer
        cover it."""
        pairs = session.exec(query).all()
        configurations = self.store.configurations(session, [cve.id for cve, _ in pairs])
        for cve, state in pairs:
            verdict, affected = applicability.evaluate(configurations.get(cve.id, []))
            if cve.evaluated_at is not None and (verdict, affected) != (cve.applicability, cve.affected_assets):
                self.store.event(
                    session,
                    cve.id,
                    SYSTEM,
                    "applicability",
                    f"Now {verdict} with {affected} affected assets, was {cve.applicability} with "
                    f"{cve.affected_assets}",
                    {"applicability": (cve.applicability, verdict), "affected_assets": (cve.affected_assets, affected)},
                )
            cve.applicability, cve.affected_assets, cve.evaluated_at = verdict.value, affected, now
            if (
                state.status == CveStatus.acknowledged
                and state.assessment in self.BOUNDED
                and affected > (state.assessed_assets or 0)
            ):
                self.reopen(session, state, f"{affected} assets affected, {state.assessed_assets} when decided")

    def expire_reviews(self, session, now: datetime) -> None:
        """Decisions whose review date has passed. A decision that the CVE does not apply goes back to triage, to
        check whether it still does not. Any other is kept, and is overdue: a risk accepted until a date, or
        an exception, lands in the backlog. That is noted once in the CVE's history, as an observation, since no one
        decided anything."""
        due = session.exec(
            select(CveState).where(CveState.status == CveStatus.acknowledged, CveState.review_by < now.date())
        ).all()
        # Noted once for each date: saving the decision again with the same date does not note it again.
        noted = self.store.noted(session, [s.cve_id for s in due], self.REVIEW_PASSED, "review_by")
        for state in due:
            if state.assessment == CveAssessment.not_applicable:
                self.reopen(session, state, f"review date {state.review_by} passed")
            elif (state.cve_id, state.review_by.isoformat()) not in noted:
                message = f"Review date {state.review_by} passed; the decision ({state.assessment}) is overdue"
                changes = {"review_by": (state.review_by, state.review_by)}
                self.store.event(session, state.cve_id, SYSTEM, self.REVIEW_PASSED, message, changes)

    def reopen(self, session, state: CveState, reason: str) -> None:
        """Take a decision back to new; the CVE's history keeps what was decided."""
        changes = {"status": (state.status, CveStatus.new)}
        for name in ("assessment", "review_by", "assessed_assets"):
            changes[name] = (getattr(state, name), None)
            setattr(state, name, None)
        state.status, state.updated_by, state.updated_at = CveStatus.new.value, SYSTEM, datetime.now(UTC)
        label = session.get(Cve, state.cve_id).cve_id
        self.audit.record(
            session,
            SYSTEM,
            "cve.state.reopened",
            f"{label} reopened: {reason}",
            subject_type="cve",
            subject_id=state.cve_id,
            subject_label=label,
            changes=changes,
        )

    # --- helpers --------------------------------------------------------
    def note_nvd_changes(self, session, cve: Cve, item: CveCreate) -> bool:
        """Note in the CVE's history what NVD changed that matters; True if CISA has newly listed it as exploited."""
        changes = {
            name: (getattr(cve, name), getattr(item, name))
            for name in self.NOTED_FIELDS
            if getattr(cve, name) != getattr(item, name)
        }
        if changes:
            message = "NVD changed " + ", ".join(f"{k} {old} → {new}" for k, (old, new) in changes.items())
            self.store.event(session, cve.id, SYSTEM, "nvd", message, changes)
        return cve.kev_added is None and item.kev_added is not None

    def conditions(
        self,
        applicability=None,
        status=None,
        assessment=None,
        resolved=None,
        kev=None,
        q=None,
        backlog=None,
        today=None,
    ) -> list:
        where = []
        if applicability:
            where.append(Cve.applicability.in_([str(a) for a in applicability]))
        if status:
            where.append(CveState.status.in_([str(s) for s in status]))
        if assessment:
            where.append(CveState.assessment.in_([str(a) for a in assessment]))
        if resolved is not None:
            where.append(self.is_resolved() if resolved else not_(self.is_resolved()))
        if backlog is not None:
            # Coalesced: a NULL assessment makes the condition NULL, which neither it nor its negation would keep.
            in_backlog = func.coalesce(self.is_in_backlog(today), False)
            where.append(in_backlog if backlog else not_(in_backlog))
        if kev is not None:
            where.append(Cve.kev_added.is_not(None) if kev else Cve.kev_added.is_(None))
        text = (q or "").strip()
        if text:
            where.append(or_(Cve.cve_id.ilike(f"%{text}%"), Cve.description.ilike(f"%{text}%")))
        return where

    @staticmethod
    def joined(*columns):
        return select(*columns).select_from(Cve).join(CveState, CveState.cve_id == Cve.id)

    @staticmethod
    def resolved(cve: Cve, state: CveState) -> bool:
        """Acknowledged for remediation, and no asset runs what it describes any more."""
        return (
            state.status == CveStatus.acknowledged
            and state.assessment == CveAssessment.remediate
            and cve.applicability == CveApplicability.not_applicable
        )

    @staticmethod
    def is_resolved():
        return and_(
            CveState.status == CveStatus.acknowledged,
            CveState.assessment == CveAssessment.remediate,
            Cve.applicability == CveApplicability.not_applicable,
        )

    @classmethod
    def is_in_backlog(cls, today: date):
        return and_(
            CveState.status == CveStatus.acknowledged,
            or_(
                CveState.assessment == CveAssessment.remediate,
                and_(
                    CveState.assessment.in_([str(a) for a in cls.LIVING_WITH]),
                    cls.is_overdue(today),
                    Cve.applicability != CveApplicability.not_applicable,
                ),
            ),
        )

    @classmethod
    def in_backlog(cls, cve: Cve, state: CveState, today: date) -> bool:
        """As the backlog filter has it: acknowledged for remediation, or a decision to live with it that is
        overdue while the CVE still applies."""
        if state.status != CveStatus.acknowledged:
            return False
        if state.assessment == CveAssessment.remediate:
            return True
        return (
            state.assessment in cls.LIVING_WITH
            and cls.overdue(state, today)
            and cve.applicability != CveApplicability.not_applicable
        )

    @staticmethod
    def overdue(state: CveState, today: date) -> bool:
        """Acknowledged with a review date that has passed."""
        return state.status == CveStatus.acknowledged and state.review_by is not None and state.review_by < today

    @staticmethod
    def is_overdue(today: date):
        """Never NULL, so that its negation is the rest: a decision without a review date is not overdue."""
        return and_(
            CveState.status == CveStatus.acknowledged, CveState.review_by.is_not(None), CveState.review_by < today
        )

    def list_item(self, cve: Cve, state: CveState) -> CveListItem:
        return CveListItem.model_validate(
            {
                **cve.model_dump(),
                "state": CveStateResponse.model_validate(state),
                "resolved": self.resolved(cve, state),
                "overdue": self.overdue(state, datetime.now(UTC).date()),
                "backlog": self.in_backlog(cve, state, datetime.now(UTC).date()),
            }
        )
