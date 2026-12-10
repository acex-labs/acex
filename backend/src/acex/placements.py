"""Where sites are: the region each site is in, directly or through its availability zone.

A site points to its most specific level, a region or an availability zone, never both. Its region, the effective
one, is its own or its zone's. Everything that asks which region or zone a site or node is in asks this class, so the
rule lives in one place.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex.models.regions import AvailabilityZone, Region
from acex.models.sites import Site
from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import select


@dataclass(frozen=True)
class Placement:
    region: str | None = None
    availability_zone: str | None = None


NOWHERE = Placement()


class Placements:
    def __init__(self, db_manager):
        self.db = db_manager

    # --- statements, for queries that run in a session of their own ----------------------------------------------

    @staticmethod
    def statement(site_names: Iterable[str] | None = None):
        """Each site's name, effective region and zone, the region and zone None where it has none; of these sites
        only when they are named."""
        statement = (
            select(Site.name, Region.name, AvailabilityZone.name)
            .select_from(Site)
            .outerjoin(AvailabilityZone, Site.availability_zone_id == AvailabilityZone.id)
            .outerjoin(Region, Region.id == func.coalesce(Site.region_id, AvailabilityZone.region_id))
        )
        return statement if site_names is None else statement.where(Site.name.in_(list(site_names)))

    @staticmethod
    def sites_in_regions(names: Iterable[str]):
        """The names of the sites whose effective region has one of these exact names, as a subquery."""
        return (
            select(Site.name)
            .outerjoin(AvailabilityZone, Site.availability_zone_id == AvailabilityZone.id)
            .join(Region, Region.id == func.coalesce(Site.region_id, AvailabilityZone.region_id))
            .where(Region.name.in_(list(names)))
        )

    @staticmethod
    def sites_in_zones(names: Iterable[str]):
        """The names of the sites in an availability zone of one of these exact names, as a subquery."""
        return (
            select(Site.name)
            .join(AvailabilityZone, Site.availability_zone_id == AvailabilityZone.id)
            .where(AvailabilityZone.name.in_(list(names)))
        )

    # --- lookups ----------------------------------------------------------------------------------------------------

    def of(self, site_names: Iterable[str] | None = None) -> dict[str, Placement]:
        """The placement of each of these sites that is placed somewhere; of every site when none are named."""
        names = None if site_names is None else set(site_names)
        if names is not None and not names:
            return {}
        statement = self.statement(names)
        session = next(self.db.get_session())
        try:
            rows = session.exec(statement).all()
        finally:
            session.close()
        return {site: Placement(region, zone) for site, region, zone in rows if region or zone}

    def of_site(self, site_name: str | None) -> Placement:
        return self.of([site_name]).get(site_name, NOWHERE) if site_name else NOWHERE

    def ids_of(self, region: str | None, zone: str | None) -> tuple[int | None, int | None]:
        """The ids of the region and the zone a site is to be placed in, by their whole names; 422 for a name that
        is not one."""
        session = next(self.db.get_session())
        try:
            region_id = self._id_of(session, Region, region, "region")
            zone_id = self._id_of(session, AvailabilityZone, zone, "availability_zone")
        finally:
            session.close()
        return region_id, zone_id

    def node_ids_at(self, site_names: Iterable[str]) -> list[int]:
        """The node instances whose logical node is at one of these sites: the ones whose region or zone changes
        when the sites are placed elsewhere."""
        names = list(set(site_names))
        if not names:
            return []
        session = next(self.db.get_session())
        try:
            statement = select(Node.id).join(LogicalNode, Node.logical_node_id == LogicalNode.id)
            return list(session.exec(statement.where(LogicalNode.site.in_(names))).all())
        finally:
            session.close()

    def site_names_in(self, region: str) -> list[str]:
        """The sites that a `region` filter on a list stands for, each once.

        The filter is made for typing into a box, so a part of a name matches every region that has it. But a whole
        region name means that region and no other: `eu` is not also `eu-north`. Names are compared ignoring case. A
        region that exists and has no sites has no sites, however many its neighbours have.
        """
        return self._site_names(Region, region, self.sites_in_regions)

    def site_names_in_zone(self, zone: str) -> list[str]:
        """The sites that an `availability_zone` filter stands for, matched as `site_names_in` matches regions."""
        return self._site_names(AvailabilityZone, zone, self.sites_in_zones)

    def allowed(self, regions: list[str], sites: list[str], zones: list[str] | None = None) -> list[str] | None:
        """The site names the `region`, `availability_zone` and `site` filters of a list allow together, or None
        when none is given.

        A region stands for its sites; several regions are every site of any of them. Zones are the same, and both
        together give the sites in one of the regions and in one of the zones. A site filter narrows that further.
        Names are compared ignoring case, as the filters on the lists are. An empty answer means no site is allowed,
        and the list is empty.
        """
        zones = zones or []
        allowed: set[str] | None = None
        if regions:
            allowed = {name for region in regions for name in self.site_names_in(region)}
        if zones:
            in_zones = {name for zone in zones for name in self.site_names_in_zone(zone)}
            allowed = in_zones if allowed is None else allowed & in_zones
        if allowed is None:
            return sites or None
        if sites:
            wanted = {site.casefold() for site in sites}
            allowed = {name for name in allowed if name.casefold() in wanted}
        return sorted(allowed)

    @staticmethod
    def _id_of(session, model, name: str | None, field: str) -> int | None:
        if name is None:
            return None
        found = session.exec(select(model.id).where(model.name == name)).first()
        if found is None:
            label = field.replace("_", " ")
            raise HTTPException(
                status_code=422,
                detail=[{"loc": ["body", field], "msg": f"no {label} named '{name}'", "type": "value_error"}],
            )
        return found

    def _site_names(self, model, pattern: str, sites_in) -> list[str]:
        wanted = pattern.casefold()
        session = next(self.db.get_session())
        try:
            names = session.exec(select(model.name).where(model.name.ilike(f"%{pattern}%"))).all()
            whole = [name for name in names if name.casefold() == wanted]
            matched = whole or names
            return sorted(set(session.exec(sites_in(matched)).all())) if matched else []
        finally:
            session.close()
