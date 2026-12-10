from typing import Annotated

from acex.inventory.uniqueness import AVAILABILITY_ZONE_NAME, as_id, require_text, unique
from acex.models.authorship import dump_with_audit
from acex.models.regions import AvailabilityZone, Region
from acex.models.sites import Site
from acex.search.match import as_list, exact_any, quick_match
from acex_devkit.models.availability_zone import (
    AvailabilityZoneCreate,
    AvailabilityZoneResponse,
    AvailabilityZoneUpdate,
)
from acex_devkit.models.pagination import PaginatedResponse
from acex_devkit.models.region import RegionSiteInfo
from fastapi import HTTPException, Query
from sqlmodel import select


class AvailabilityZoneService:
    """Availability zones: parts of a region, such as a data centre, that sites can be placed in.

    A zone is always in one region. Its sites are in that region, so moving or renaming a zone gives the nodes at
    them another region or zone, and the telemetry agents covering them a new config.
    """

    def __init__(self, adapter, db_manager, inventory=None):
        self.adapter = adapter
        self.db = db_manager
        self.inventory = inventory

    def _response(self, zone: AvailabilityZone, with_sites: bool = True) -> AvailabilityZoneResponse:
        session = next(self.db.get_session())
        try:
            region = session.get(Region, zone.region_id)
            sites = (
                session.exec(select(Site).where(Site.availability_zone_id == zone.id).order_by(Site.name)).all()
                if with_sites
                else []
            )
        finally:
            session.close()
        return AvailabilityZoneResponse(
            **dump_with_audit(zone),
            region=region.name,
            sites=[RegionSiteInfo(**site.model_dump(), availability_zone=zone.name) for site in sites],
        )

    def _existing(self, id: str) -> AvailabilityZone:
        zone = self.adapter.get(id)
        if zone is None:
            raise HTTPException(status_code=404, detail="Availability zone not found")
        return zone

    async def create(self, zone: AvailabilityZoneCreate) -> AvailabilityZoneResponse:
        name = require_text(zone.name, "name")
        region_id, _ = self.inventory.placements.ids_of(zone.region, None)
        fields = zone.model_dump(exclude={"region"}) | {"name": name, "region_id": region_id}
        async with unique(self.adapter, AVAILABILITY_ZONE_NAME, name):
            created = self.adapter.create(AvailabilityZone(**fields))
        return self._response(created)

    async def get(self, id: str) -> AvailabilityZoneResponse:
        return self._response(self._existing(id))

    async def query(
        self,
        region: Annotated[list[str] | None, Query()] = None,
        limit: int | None = 100,  # None: every item
        offset: int = 0,
        q: str | None = None,  # text found in the name or display name
    ) -> PaginatedResponse[AvailabilityZoneResponse]:
        """The availability zones, a page of them. `region` may be given more than once and matches a whole region
        name, ignoring case; `q` is found in the name or display name. The zones are listed without their sites."""
        extra_filters = []
        regions = as_list(region)
        if regions:
            in_regions = select(Region.id).where(exact_any(Region.name, regions))
            extra_filters.append(AvailabilityZone.region_id.in_(in_regions))
        text = (q or "").strip()
        if text:
            extra_filters.append(quick_match(text, (AvailabilityZone.name, AvailabilityZone.display_name)))
        result = self.adapter.query(extra_filters=extra_filters or None, limit=limit, offset=offset)
        items = [self._response(zone, with_sites=False) for zone in result["items"]]
        return PaginatedResponse(items=items, total=result["total"], limit=limit, offset=offset)

    async def update(self, id: str, zone: AvailabilityZoneUpdate) -> AvailabilityZoneResponse:
        current = self._existing(id)
        fields = zone.model_dump(exclude_unset=True, exclude={"region"})
        if "name" in fields:
            fields["name"] = require_text(fields["name"], "name")
        if "region" in zone.model_fields_set:
            fields["region_id"], _ = self.inventory.placements.ids_of(require_text(zone.region, "region"), None)
        renamed = "name" in fields and fields["name"] != current.name
        moved = renamed or fields.get("region_id", current.region_id) != current.region_id
        placements = self.inventory.placements
        node_ids = placements.node_ids_at(placements.site_names_in_zone(current.name)) if moved else []
        name = fields.get("name")
        async with unique(self.adapter, AVAILABILITY_ZONE_NAME, name, exclude_id=as_id(id), skip=not renamed):
            with self.inventory.telemetry_agent_manager.bumping_revisions_for_nodes(node_ids):
                updated = self.adapter.update(id, fields)
        return self._response(updated)

    async def delete(self, id: str):
        """Delete a zone no site is in. One with sites is refused (409): moving them is a choice of its own."""
        zone = self._existing(id)
        session = next(self.db.get_session())
        try:
            sites = session.exec(select(Site.name).where(Site.availability_zone_id == zone.id)).all()
        finally:
            session.close()
        if sites:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "in_use",
                    "message": f"Availability zone '{zone.name}' still has sites.",
                    "sites": sorted(sites),
                },
            )
        return self.adapter.delete(id)
