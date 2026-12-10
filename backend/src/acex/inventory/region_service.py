import inspect

from acex.inventory.uniqueness import REGION_NAME, as_id, require_text, unique
from acex.models.authorship import dump_with_audit
from acex.models.regions import AvailabilityZone, Region
from acex.models.sites import Site
from acex.search.match import quick_match
from acex_devkit.models.pagination import PaginatedResponse
from acex_devkit.models.region import RegionCreate, RegionResponse, RegionSiteInfo, RegionUpdate, RegionZoneInfo
from fastapi import HTTPException
from sqlmodel import or_, select


class RegionService:
    def __init__(self, adapter, db_manager, inventory=None):
        self.adapter = adapter
        self.db = db_manager
        self.inventory = inventory

    async def _call_method(self, method, *args, **kwargs):
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        else:
            return method(*args, **kwargs)

    def _enrich_data(self, region) -> RegionResponse | None:
        """The region with its availability zones and every site in it, directly or through a zone."""
        if region is None:
            return None
        session = next(self.db.get_session())
        try:
            zones = session.exec(
                select(AvailabilityZone).where(AvailabilityZone.region_id == region.id).order_by(AvailabilityZone.name)
            ).all()
            zone_names = {zone.id: zone.name for zone in zones}
            sites = session.exec(
                select(Site)
                .where(or_(Site.region_id == region.id, Site.availability_zone_id.in_(list(zone_names))))
                .order_by(Site.name)
            ).all()
        finally:
            session.close()
        return RegionResponse(
            **dump_with_audit(region),
            availability_zones=[RegionZoneInfo(**zone.model_dump()) for zone in zones],
            sites=[
                RegionSiteInfo(**site.model_dump(), availability_zone=zone_names.get(site.availability_zone_id))
                for site in sites
            ],
        )

    async def create(self, region: RegionCreate) -> RegionResponse:
        name = require_text(region.name, "name")
        async with unique(self.adapter, REGION_NAME, name):
            created = await self._call_method(self.adapter.create, Region(**region.model_dump() | {"name": name}))
        return self._enrich_data(created)

    async def get(self, id: str) -> RegionResponse:
        result = await self._call_method(self.adapter.get, id)
        if result is None:
            raise HTTPException(status_code=404, detail="Region not found")
        return self._enrich_data(result)

    async def query(
        self,
        name: str = None,
        display_name: str = None,
        limit: int | None = 100,  # None: every item
        offset: int = 0,
        include_sites: bool = False,
        q: str | None = None,  # text found in the name or display name
    ) -> PaginatedResponse[RegionResponse]:

        query_filters = {
            k: v
            for k, v in {
                "name": name,
                "display_name": display_name,
            }.items()
            if v is not None
        }

        extra_filters = []
        text = (q or "").strip()
        if text:
            extra_filters.append(quick_match(text, (Region.name, Region.display_name)))

        result = await self._call_method(
            self.adapter.query, filters=query_filters, extra_filters=extra_filters or None, limit=limit, offset=offset
        )
        if include_sites:
            items = [self._enrich_data(r) for r in result["items"]]
        else:
            items = [RegionResponse.model_validate(r) for r in result["items"]]
        return PaginatedResponse(items=items, total=result["total"], limit=limit, offset=offset)

    async def update(self, id: str, region: RegionUpdate) -> RegionResponse:
        """Change the fields given. A new name is the name of the region of every site in it: the telemetry agents
        covering their nodes get a new config."""
        current = await self._call_method(self.adapter.get, id)
        if current is None:
            raise HTTPException(status_code=404, detail="Region not found")
        fields = region.model_dump(exclude_unset=True)
        if "name" in fields:
            fields["name"] = require_text(fields["name"], "name")
        renamed = "name" in fields and fields["name"] != current.name
        placements = self.inventory.placements
        node_ids = placements.node_ids_at(placements.site_names_in(current.name)) if renamed else []
        async with unique(self.adapter, REGION_NAME, fields.get("name"), exclude_id=as_id(id), skip=not renamed):
            with self.inventory.telemetry_agent_manager.bumping_revisions_for_nodes(node_ids):
                updated = await self._call_method(self.adapter.update, id, fields)
        return self._enrich_data(updated)

    async def delete(self, id: str):
        """Delete a region that nothing is in. One with availability zones or sites is refused (409): moving them is
        a choice of its own."""
        region = await self._call_method(self.adapter.get, id)
        if region is None:
            raise HTTPException(status_code=404, detail="Region not found")
        session = next(self.db.get_session())
        try:
            zones = session.exec(select(AvailabilityZone.name).where(AvailabilityZone.region_id == region.id)).all()
            sites = session.exec(select(Site.name).where(Site.region_id == region.id)).all()
        finally:
            session.close()
        if zones or sites:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "in_use",
                    "message": f"Region '{region.name}' still has availability zones or sites.",
                    "availability_zones": sorted(zones),
                    "sites": sorted(sites),
                },
            )
        return await self._call_method(self.adapter.delete, id)

    @property
    def capabilities(self):
        return self.adapter.capabilities

    def path(self, capability):
        return self.adapter.path(capability)

    def http_verb(self, capability):
        return self.adapter.http_verb(capability)
