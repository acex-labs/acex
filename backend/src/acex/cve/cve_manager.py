from datetime import UTC, date, datetime

from acex.audit import SYSTEM, AuditLog
from acex.cve.applicability import Applicability, CveInventory, CveMatches, InventoryAsset
from acex.cve.store import CveStore
from acex.models.cve import Cve, CveCpeMatch, CveManualTarget, CveMatch, CveState, CveSyncState
from acex_devkit.models.cpe import Cpe
from acex_devkit.models.cve import (
    CveApplicability,
    CveAssessment,
    CveCreate,
    CveEventResponse,
    CveHandling,
    CveList,
    CveListItem,
    CveResponse,
    CveStateResponse,
    CveStateUpdate,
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

    What a CVE's content means for each platform is kept by hashes (see CveMatches), and the applicability worked out
    from it is kept on each CVE: for every CVE when the inventory changes, which is noticed whenever CVEs are read or
    brought in; nothing else needs to tell this manager that an asset was upgraded. Decisions people made are
    reopened when more assets are affected than when they were made, and when one that the CVE does not apply
    expires; they are flagged as updated when NVD has changed the CVE since.
    """

    #: NVD fields whose change is worth a line in the CVE's history.
    NOTED_FIELDS = ("vuln_status", "description", "cvss_score", "base_severity", "kev_added")
    #: Noted fields the message names without their values, which are long.
    NOTED_BY_NAME = ("description",)
    #: Decisions that hold for the assets affected when they were made, and only while the CVE is not known to be
    #: exploited.
    BOUNDED = (CveAssessment.not_applicable, CveAssessment.exception)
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
    #: The order of the backlog, given as sort "backlog": what has expired first, then what CISA wants fixed soonest,
    #: then the most severe and the most widespread.
    BACKLOG_SORT = "backlog"
    #: The kind of observation that a decision expired.
    EXPIRED = "expired"
    #: Prefix of the sync state key of a CPE product.
    SYNCED = "nvd:"
    #: CVEs worked out together when all are: their configurations are read a batch at a time.
    BATCH = 500

    def __init__(self, db_manager):
        self.db = db_manager
        self.inventory = CveInventory(db_manager)
        self.store = CveStore()
        self.matches = CveMatches(self.store)
        self.audit = AuditLog(db_manager)

    # --- reading --------------------------------------------------------
    def query(
        self,
        applicability: list[CveApplicability] | None = None,
        handling: list[CveHandling] | None = None,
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
        contains on the CVE ID and description. `backlog` keeps what is to be fixed: CVEs to be remediated, and
        exceptions that have expired while the CVE still applies. Ties in the sort go by
        severity, the most severe first; sort "backlog" orders the backlog."""
        if sort not in self.SORTS and sort != self.BACKLOG_SORT:
            valid = sorted([*self.SORTS, self.BACKLOG_SORT])
            raise HTTPException(status_code=400, detail=f"Invalid sort field '{sort}'. Valid: {valid}")
        self.reconcile()
        today = datetime.now(UTC).date()
        shared = self.conditions(assessment=assessment, resolved=resolved, kev=kev, q=q, backlog=backlog, today=today)
        by_applicability = self.conditions(applicability=applicability)
        by_handling = self.conditions(handling=handling)
        if sort == self.BACKLOG_SORT:
            ordering = [
                case((self.is_expired(today), 0), else_=1),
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
        where = [*shared, *by_applicability, *by_handling]
        session = next(self.db.get_session())
        try:
            total = session.exec(self.joined(func.count()).where(*where)).one()
            rows = session.exec(
                self.joined(Cve, CveState).where(*where).order_by(*ordering).offset(offset).limit(limit)
            ).all()
            per_applicability = dict(
                session.exec(
                    self.joined(Cve.applicability, func.count())
                    .where(*shared, *by_handling)
                    .group_by(Cve.applicability)
                ).all()
            )
            handling_of = self.handling_of()
            per_handling = dict(
                session.exec(
                    self.joined(handling_of, func.count()).where(*shared, *by_applicability).group_by(handling_of)
                ).all()
            )
            return CveList(
                items=[self.list_item(cve, state) for cve, state in rows],
                total=total,
                limit=limit,
                offset=offset,
                applicability_counts={a: per_applicability.get(a, 0) for a in CveApplicability},
                handling_counts={h: per_handling.get(h, 0) for h in CveHandling},
            )
        finally:
            session.close()

    #: The severities a node's exposure is counted in.
    EXPOSED_SEVERITIES = ("critical", "high")
    #: The handlings that are to be triaged: nothing decided, or NVD changed the CVE since it was.
    TO_TRIAGE = (CveHandling.untriaged, CveHandling.updated)

    def exposure(self) -> dict[int, dict[str, int]]:
        """Per node, the CVEs that affect one of its assets and are not resolved, by severity, and how many of them
        are to be triaged (counted as `untriaged`). A CVE assessed as not concerning us does not count; one with an
        exception still does, since the node still runs it."""
        assets = self.inventory.read()
        self.reconcile(assets)
        applicability = Applicability(assets)
        session = next(self.db.get_session())
        try:
            rows = session.exec(
                self.joined(Cve.id, Cve.base_severity, self.handling_of(), CveMatch.platform_hash)
                .join(CveMatch, CveMatch.cve_hash == Cve.content_hash)
                .where(
                    CveMatch.verdict == CveApplicability.affected.value,
                    Cve.applicability == CveApplicability.affected.value,
                    not_(self.is_resolved()),
                    or_(CveState.assessment.is_(None), CveState.assessment != CveAssessment.not_applicable.value),
                )
            ).all()
        finally:
            session.close()
        nodes: dict[int, set[int]] = {}
        facts: dict[int, tuple[str, bool]] = {}
        for cve_id, severity, handling, platform_hash in rows:
            nodes.setdefault(cve_id, set()).update(applicability.nodes.get(platform_hash, ()))
            facts[cve_id] = ((severity or "").lower(), handling in self.TO_TRIAGE)
        exposure: dict[int, dict[str, int]] = {}
        for cve_id, (severity, to_triage) in facts.items():
            for node_id in nodes[cve_id]:
                counts = exposure.setdefault(node_id, {s: 0 for s in (*self.EXPOSED_SEVERITIES, "untriaged")})
                if severity in self.EXPOSED_SEVERITIES:
                    counts[severity] += 1
                if to_triage:
                    counts["untriaged"] += 1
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
            verdicts = self.matches.read(session, [cve.content_hash])[cve.content_hash]
            return CveResponse.model_validate(
                {
                    **self.list_item(cve, state).model_dump(),
                    **cve.model_dump(),
                    **self.store.lists(session, id),
                    "assets": Applicability(assets).assets_of(verdicts),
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
                if state.assessment in self.BOUNDED:
                    self.reopen(session, state, "listed by CISA as exploited in the wild")
            self.settle(session, assets, now, wait=True)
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
            assessed = update.assessment is not None
            state.assessed_assets = cve.affected_assets if assessed else None
            state.assessed_hash = cve.content_hash if assessed else None
            state.updated_by, state.updated_at = actor, datetime.now(UTC)
            changes = {k: (old, getattr(update, k)) for k, old in before.items() if old != getattr(update, k)}
            summary = f"assessed {cve.cve_id} as {update.assessment}" if assessed else f"set {cve.cve_id} untriaged"
            self.audit.record(
                session,
                actor,
                "cve.state.set",
                f"{actor} {summary}",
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
    def reconcile(self, assets: list[InventoryAsset] | None = None) -> None:
        """Bring applicability up to date with the CVEs and the inventory, and handle decisions that expired."""
        session = next(self.db.get_session())
        try:
            self.settle(session, self.inventory.read() if assets is None else assets, datetime.now(UTC))
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def settle(self, session, assets: list[InventoryAsset], now: datetime, wait: bool = False) -> None:
        """Match what is new, then work out what the CVEs matched anew affect; every CVE if the inventory changed
        since that was last done. Then handle decisions that expired. One session at a time: without `wait`, nothing
        is done while another session is doing it."""
        if not self.matches.lock(session, wait):
            return
        self.hash_unhashed(session)
        changed = self.matches.refresh(session, assets)
        applicability = Applicability(assets)
        stored = session.get(CveSyncState, "inventory")
        if stored is None or stored.value != applicability.fingerprint:
            ids = session.exec(select(Cve.id).order_by(Cve.id)).all()
            session.merge(CveSyncState(key="inventory", value=applicability.fingerprint, updated_at=now))
        else:
            ids = sorted(changed)
        for start in range(0, len(ids), self.BATCH):
            self.evaluate(session, applicability, ids[start : start + self.BATCH], now)
        self.expire(session, now)

    def hash_unhashed(self, session) -> None:
        """Give a CVE stored without a content hash one from what is stored, and take its decision as made
        against it."""
        for cve in session.exec(select(Cve).where(Cve.content_hash.is_(None))).all():
            cve.content_hash = self.store.digest(self.store.stored(session, cve))
            state = session.get(CveState, cve.id)
            if state is not None and state.assessment is not None and state.assessed_hash is None:
                state.assessed_hash = cve.content_hash
        session.flush()

    def evaluate(self, session, applicability: Applicability, ids: list[int], now: datetime) -> None:
        """Work out what each CVE affects, note what changed, and reopen decisions that no longer cover it."""
        pairs = session.exec(self.joined(Cve, CveState).where(Cve.id.in_(ids))).all()
        verdicts = self.matches.read(session, [cve.content_hash for cve, _ in pairs])
        configured = set(session.exec(select(CveCpeMatch.cve_id).where(CveCpeMatch.cve_id.in_(ids)).distinct()))
        for cve, state in pairs:
            verdict, affected = applicability.evaluate(verdicts[cve.content_hash], cve.id in configured)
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
            if state.assessment in self.BOUNDED and affected > (state.assessed_assets or 0):
                self.reopen(session, state, f"{affected} assets affected, {state.assessed_assets} when decided")

    def expire(self, session, now: datetime) -> None:
        """Decisions valid until a date that has passed. A decision that the CVE does not apply goes back to triage,
        to check whether it still does not. An exception is kept, and has expired: it lands in the backlog. That is
        noted once in the CVE's history, as an observation, since no one decided anything."""
        due = session.exec(select(CveState).where(CveState.valid_until < now.date())).all()
        # Noted once for each date: saving the decision again with the same date does not note it again.
        noted = self.store.noted(session, [s.cve_id for s in due], self.EXPIRED, "valid_until")
        for state in due:
            if state.assessment == CveAssessment.not_applicable:
                self.reopen(session, state, f"the decision expired {state.valid_until}")
            elif (state.cve_id, state.valid_until.isoformat()) not in noted:
                message = f"The {state.assessment} expired {state.valid_until}"
                changes = {"valid_until": (state.valid_until, state.valid_until)}
                self.store.event(session, state.cve_id, SYSTEM, self.EXPIRED, message, changes)

    def reopen(self, session, state: CveState, reason: str) -> None:
        """Take a decision back to untriaged; the CVE's history keeps what was decided. The rationale is kept, to start
        the next decision from."""
        changes = {}
        for name in ("assessment", "valid_until", "assessed_assets", "assessed_hash"):
            changes[name] = (getattr(state, name), None)
            setattr(state, name, None)
        state.updated_by, state.updated_at = SYSTEM, datetime.now(UTC)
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
        parts = [k if k in self.NOTED_BY_NAME else f"{k} {old} → {new}" for k, (old, new) in changes.items()]
        if cve.content_hash not in (None, self.store.digest(item)):
            before = self.store.stored(session, cve)
            if sorted(set(before.cwes)) != sorted(set(item.cwes)):
                parts.append("the weaknesses")
            if before.configurations != item.configurations:
                parts.append("the vulnerable configurations")
        if parts:
            self.store.event(session, cve.id, SYSTEM, "nvd", "NVD changed " + ", ".join(parts), changes)
        return cve.kev_added is None and item.kev_added is not None

    def conditions(
        self,
        applicability=None,
        handling=None,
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
        if handling:
            where.append(self.handling_of().in_([str(h) for h in handling]))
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
    def handling(cve: Cve, state: CveState) -> CveHandling:
        if state.assessment is None:
            return CveHandling.untriaged
        if state.assessed_hash is not None and state.assessed_hash != cve.content_hash:
            return CveHandling.updated
        return CveHandling(state.assessment)

    @staticmethod
    def handling_of():
        """The handling, as SQL. A decision without the hash it was made against is not flagged."""
        return case(
            (CveState.assessment.is_(None), CveHandling.untriaged.value),
            (CveState.assessed_hash != Cve.content_hash, CveHandling.updated.value),
            else_=CveState.assessment,
        )

    @staticmethod
    def resolved(cve: Cve, state: CveState) -> bool:
        """To be remediated, and no asset runs what it describes any more."""
        return state.assessment == CveAssessment.remediate and cve.applicability == CveApplicability.not_applicable

    @staticmethod
    def is_resolved():
        return and_(
            CveState.assessment == CveAssessment.remediate,
            Cve.applicability == CveApplicability.not_applicable,
        )

    @classmethod
    def is_in_backlog(cls, today: date):
        return or_(
            CveState.assessment == CveAssessment.remediate,
            and_(
                CveState.assessment == CveAssessment.exception,
                cls.is_expired(today),
                Cve.applicability != CveApplicability.not_applicable,
            ),
        )

    @classmethod
    def in_backlog(cls, cve: Cve, state: CveState, today: date) -> bool:
        """As the backlog filter has it: to be remediated, or an exception that has expired while the CVE still
        applies."""
        if state.assessment == CveAssessment.remediate:
            return True
        return (
            state.assessment == CveAssessment.exception
            and cls.expired(state, today)
            and cve.applicability != CveApplicability.not_applicable
        )

    @staticmethod
    def expired(state: CveState, today: date) -> bool:
        """Valid until a date that has passed."""
        return state.valid_until is not None and state.valid_until < today

    @staticmethod
    def is_expired(today: date):
        """Never NULL, so that its negation is the rest: a decision without a date has not expired."""
        return and_(CveState.valid_until.is_not(None), CveState.valid_until < today)

    def list_item(self, cve: Cve, state: CveState) -> CveListItem:
        return CveListItem.model_validate(
            {
                **cve.model_dump(),
                "state": CveStateResponse.model_validate(state),
                "handling": self.handling(cve, state),
                "resolved": self.resolved(cve, state),
                "expired": self.expired(state, datetime.now(UTC).date()),
                "backlog": self.in_backlog(cve, state, datetime.now(UTC).date()),
            }
        )
