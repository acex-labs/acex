from collections import defaultdict
from datetime import date

from acex.models.cve import Cve, CveCpeMatch, CveCwe, CveEvent, CveEventChange, CveReference
from acex_devkit.models.cpe import Cpe, CpeConfiguration, CpeMatch, CpeNode
from acex_devkit.models.cve import CveCreate, CveEventResponse
from acex_devkit.models.cve import CveReference as CveReferenceModel
from sqlalchemy import delete
from sqlmodel import select


class CveStore:
    """A CVE's lists - weaknesses, references, vulnerable configurations - in their own tables, and its history.

    A scan replaces the lists of a CVE whole: NVD sends them whole.
    """

    #: The fields of a CVE kept in its own row; the rest of CveCreate is kept in the tables here.
    LISTS = {"cwes", "references", "configurations"}
    BOUNDS = ("version_start_including", "version_start_excluding", "version_end_including", "version_end_excluding")

    # --- writing --------------------------------------------------------
    def write(self, session, cves: list[tuple[Cve, CveCreate]]) -> None:
        """Set the CVEs' fields and replace their lists. The CVEs must have their IDs."""
        ids = [cve.id for cve, _ in cves]
        for table in (CveCwe, CveReference, CveCpeMatch):
            session.exec(delete(table).where(table.cve_id.in_(ids)))
        for cve, item in cves:
            for name in CveCreate.model_fields.keys() - self.LISTS:
                setattr(cve, name, getattr(item, name))
            session.add_all(CveCwe(cve_id=cve.id, cwe=cwe) for cwe in dict.fromkeys(item.cwes))
            session.add_all(CveReference(cve_id=cve.id, url=r.url, tags=", ".join(r.tags)) for r in item.references)
            session.add_all(self.matches(cve.id, item.configurations))

    def matches(self, cve_id: int, configurations: list[CpeConfiguration]) -> list[CveCpeMatch]:
        rows = []
        for c, configuration in enumerate(configurations):
            for n, node in enumerate(configuration.nodes):
                for match in node.matches:
                    cpe = Cpe.parse(match.criteria)
                    rows.append(
                        CveCpeMatch(
                            cve_id=cve_id,
                            configuration=c,
                            configuration_operator=configuration.operator,
                            configuration_negate=configuration.negate,
                            node=n,
                            node_operator=node.operator,
                            node_negate=node.negate,
                            criteria=match.criteria,
                            vulnerable=match.vulnerable,
                            **cpe.model_dump(),
                            **{name: getattr(match, name) for name in self.BOUNDS},
                        )
                    )
        return rows

    def event(self, session, cve_id: int, actor: str, kind: str, message: str, changes: dict | None = None) -> None:
        """Note something in a CVE's history; `changes` maps a field to its value before and after."""
        session.add(
            CveEvent(
                cve_id=cve_id,
                actor=actor,
                kind=kind,
                message=message,
                changes=[
                    CveEventChange(field=field, old_value=self.text(old), new_value=self.text(new))
                    for field, (old, new) in (changes or {}).items()
                ],
            )
        )

    # --- reading --------------------------------------------------------
    def configurations(self, session, ids: list[int]) -> dict[int, list[CpeConfiguration]]:
        """The vulnerable configurations of each CVE, rebuilt in NVD's order. A CVE with none is left out."""
        rows = session.exec(
            select(CveCpeMatch)
            .where(CveCpeMatch.cve_id.in_(ids))
            .order_by(CveCpeMatch.cve_id, CveCpeMatch.configuration, CveCpeMatch.node, CveCpeMatch.id)
        ).all()
        configurations: dict[int, dict[int, CpeConfiguration]] = defaultdict(dict)
        nodes: dict[tuple[int, int, int], CpeNode] = {}
        for row in rows:
            configuration = configurations[row.cve_id].setdefault(
                row.configuration,
                CpeConfiguration(operator=row.configuration_operator, negate=row.configuration_negate),
            )
            key = (row.cve_id, row.configuration, row.node)
            if key not in nodes:
                nodes[key] = CpeNode(operator=row.node_operator, negate=row.node_negate)
                configuration.nodes.append(nodes[key])
            nodes[key].matches.append(
                CpeMatch(
                    criteria=row.criteria,
                    vulnerable=row.vulnerable,
                    **{name: getattr(row, name) for name in self.BOUNDS},
                )
            )
        return {cve_id: list(built.values()) for cve_id, built in configurations.items()}

    def lists(self, session, cve_id: int) -> dict:
        """A CVE's lists as CveCreate has them."""
        cwes = session.exec(select(CveCwe.cwe).where(CveCwe.cve_id == cve_id).order_by(CveCwe.cwe)).all()
        references = session.exec(
            select(CveReference).where(CveReference.cve_id == cve_id).order_by(CveReference.id)
        ).all()
        return {
            "cwes": list(cwes),
            "references": [CveReferenceModel(url=r.url, tags=[t for t in r.tags.split(", ") if t]) for r in references],
            "configurations": self.configurations(session, [cve_id]).get(cve_id, []),
        }

    def noted(self, session, cve_ids: list[int], kind: str, field: str) -> set[tuple[int, str | None]]:
        """The values `field` was noted with in each CVE's observations of `kind`, as (CVE, value)."""
        rows = session.exec(
            select(CveEvent.cve_id, CveEventChange.new_value)
            .join(CveEventChange, CveEventChange.event_id == CveEvent.id)
            .where(CveEvent.cve_id.in_(cve_ids), CveEvent.kind == kind, CveEventChange.field == field)
        ).all()
        return set(rows)

    def events(self, session, cve_id: int) -> list[CveEventResponse]:
        """What ACEX observed of a CVE, the latest first."""
        rows = session.exec(select(CveEvent).where(CveEvent.cve_id == cve_id).order_by(CveEvent.id.desc())).all()
        return [
            CveEventResponse(
                id=e.id,
                source="observation",
                at=e.at,
                actor=e.actor,
                kind=e.kind,
                message=e.message,
                changes={c.field: [c.old_value, c.new_value] for c in e.changes},
            )
            for e in rows
        ]

    @staticmethod
    def text(value) -> str | None:
        if value is None:
            return None
        return value.isoformat() if isinstance(value, date) else str(value)
