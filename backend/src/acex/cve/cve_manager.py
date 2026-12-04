from datetime import UTC, datetime

from acex.audit import SYSTEM, AuditLog
from acex.cve.applicability import Applicability, CveInventory
from acex.cve.store import CveStore
from acex.models.cve import Cve, CveState, CveSyncState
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
    CveTargetSynced,
)
from fastapi import HTTPException
from sqlalchemy import and_, case, func, not_, or_
from sqlmodel import select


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
    }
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
        q: str | None = None,
        sort: str = "applicability",
        order: str = "asc",
        limit: int = 100,
        offset: int = 0,
    ) -> CveList:
        """A page of CVEs. Every filter narrows the result together with the others; `q` is a case-insensitive
        contains on the CVE ID and description. Ties in the sort go by severity, the most severe first."""
        if sort not in self.SORTS:
            raise HTTPException(status_code=400, detail=f"Invalid sort field '{sort}'. Valid: {sorted(self.SORTS)}")
        self.reconcile()
        shared = self.conditions(assessment=assessment, resolved=resolved, kev=kev, q=q)
        by_applicability = self.conditions(applicability=applicability)
        by_status = self.conditions(status=status)
        key = self.SORTS[sort]
        ordering = [key.desc() if order == "desc" else key.asc(), self.SORTS["cvss_score"].desc(), Cve.cve_id.desc()]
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
        """The platform products of the inventory, which a sync fetches CVEs for when told nothing else, each with
        when it was last synced."""
        targets = self.inventory.targets()
        session = next(self.db.get_session())
        try:
            keys = [self.SYNCED + t.cpe for t in targets]
            synced = {r.key: r.value for r in session.exec(select(CveSyncState).where(CveSyncState.key.in_(keys)))}
        finally:
            session.close()
        for target in targets:
            if self.SYNCED + target.cpe in synced:
                target.last_synced = datetime.fromisoformat(synced[self.SYNCED + target.cpe])
        return targets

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
        due = session.exec(
            select(CveState).where(CveState.status == CveStatus.acknowledged, CveState.review_by < now.date())
        ).all()
        for state in due:
            self.reopen(session, state, f"review date {state.review_by} passed")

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

    def conditions(self, applicability=None, status=None, assessment=None, resolved=None, kev=None, q=None) -> list:
        where = []
        if applicability:
            where.append(Cve.applicability.in_([str(a) for a in applicability]))
        if status:
            where.append(CveState.status.in_([str(s) for s in status]))
        if assessment:
            where.append(CveState.assessment.in_([str(a) for a in assessment]))
        if resolved is not None:
            is_resolved = and_(
                CveState.status == CveStatus.acknowledged,
                CveState.assessment == CveAssessment.remediate,
                Cve.applicability != CveApplicability.affected,
            )
            where.append(is_resolved if resolved else not_(is_resolved))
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
        return (
            state.status == CveStatus.acknowledged
            and state.assessment == CveAssessment.remediate
            and cve.applicability != CveApplicability.affected
        )

    def list_item(self, cve: Cve, state: CveState) -> CveListItem:
        return CveListItem.model_validate(
            {
                **cve.model_dump(),
                "state": CveStateResponse.model_validate(state),
                "resolved": self.resolved(cve, state),
            }
        )
