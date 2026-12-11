import inspect
from typing import Annotated

from acex.inventory.uniqueness import SITE_NAME, as_id, require_text, unique
from acex.models.authorship import dump_with_audit
from acex.models.sites import Site
from acex.placements import NOWHERE, Placement
from acex.search.match import as_list, distinct_values, exact_any, quick_match
from acex_devkit.models.contact import ContactResponse
from acex_devkit.models.pagination import PaginatedResponse
from acex_devkit.models.site import SiteCreate, SiteResponse, SiteUpdate
from fastapi import HTTPException, Query
from pydantic import BaseModel


class SiteFilterOptions(BaseModel):
    """The values the site list can be filtered on that are not a fixed set: the ones sites have."""

    country: list[str]
    city: list[str]


class SiteService:
    """Service layer för Site business logic."""

    def __init__(self, adapter, inventory=None):
        self.adapter = adapter
        self.inventory = inventory

    async def _call_method(self, method, *args, **kwargs):
        """Helper för att hantera både sync och async metoder."""
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        else:
            return method(*args, **kwargs)

    async def _enrich_data(self, site, placement: Placement | None = None):
        """Berika site med tillhörande kontakter via assignments, och var den är placerad."""
        if site is None:
            return None
        data = dump_with_audit(site) if hasattr(site, "model_dump") else dict(site)
        contacts = []
        if self.inventory and hasattr(self.inventory, "contact_assignment_manager"):
            assignments = self.inventory.contact_assignment_manager.list_assignments(site_name=site.name)
            for a in assignments:
                result = await self.inventory.contacts.query(name=a.contact_name)
                if result.items:
                    contacts.append(ContactResponse.model_validate(result.items[0].model_dump()))
        data["contacts"] = contacts
        placement = placement or self.inventory.placements.of_site(site.name)
        data["region"], data["availability_zone"] = placement.region, placement.availability_zone
        return SiteResponse(**data)

    async def create(self, site: SiteCreate) -> SiteResponse:
        name = require_text(site.name, "name")
        region_id, zone_id = self.inventory.placements.ids_of(site.region, site.availability_zone)
        fields = site.model_dump(exclude={"region", "availability_zone"}) | {"name": name}
        async with unique(self.adapter, SITE_NAME, name):
            created = await self._call_method(
                self.adapter.create, Site(**fields, region_id=region_id, availability_zone_id=zone_id)
            )
        return await self._enrich_data(created)

    async def get(self, id: str) -> SiteResponse:
        result = await self._call_method(self.adapter.get, id)
        return await self._enrich_data(result)

    async def query(
        self,
        name: str = None,
        display_name: str = None,
        city: Annotated[list[str] | None, Query()] = None,
        country: Annotated[list[str] | None, Query()] = None,
        region: Annotated[list[str] | None, Query()] = None,
        availability_zone: Annotated[list[str] | None, Query()] = None,
        limit: int | None = 100,  # None: every item
        offset: int = 0,
        q: str | None = None,  # text found in the name, display name, city, country or address
    ) -> PaginatedResponse[SiteResponse]:
        """The sites, filtered and searched, a page of them.

        `city`, `country`, `region` and `availability_zone` may each be given more than once: a site matches a filter
        when it has any of its values. `city` and `country` match a whole value, ignoring case. A `region` is every
        site in it, directly or through its availability zones, and an `availability_zone` every site in that zone.
        `name` and `display_name` are matched as a part of the name. Every filter narrows the result together with
        the others, and with `q`.
        """

        query_filters = {
            k: v
            for k, v in {
                "name": name,
                "display_name": display_name,
            }.items()
            if v is not None
        }

        extra_filters = []
        site_names = self.inventory.placements.allowed(as_list(region), [], as_list(availability_zone))
        if site_names is not None and not site_names:
            return PaginatedResponse(items=[], total=0, limit=limit, offset=offset)
        if site_names:
            extra_filters.append(exact_any(Site.name, site_names))
        cities, countries = as_list(city), as_list(country)
        if cities:
            extra_filters.append(exact_any(Site.city, cities))
        if countries:
            extra_filters.append(exact_any(Site.country, countries))
        text = (q or "").strip()
        if text:
            extra_filters.append(
                quick_match(text, (Site.name, Site.display_name, Site.city, Site.country, Site.address))
            )

        result = await self._call_method(
            self.adapter.query, filters=query_filters, extra_filters=extra_filters or None, limit=limit, offset=offset
        )
        placements = self.inventory.placements.of(s.name for s in result["items"])
        items = [await self._enrich_data(s, placements.get(s.name, NOWHERE)) for s in result["items"]]
        return PaginatedResponse(items=items, total=result["total"], limit=limit, offset=offset)

    async def update(self, id: str, site: SiteUpdate) -> SiteResponse:
        """Change the fields given. Giving `region` or `availability_zone` replaces the site's placement with what is
        given, and null places it nowhere. The nodes at a site that moves are in another region then, so the
        telemetry agents covering them get a new config."""
        current = await self._call_method(self.adapter.get, id)
        if current is None:
            raise HTTPException(status_code=404, detail="Site not found")
        given = site.model_fields_set
        fields = site.model_dump(include=given - {"region", "availability_zone"})
        if "name" in fields:
            fields["name"] = require_text(fields["name"], "name")
        placed = given & {"region", "availability_zone"}
        if placed:
            region_id, zone_id = self.inventory.placements.ids_of(site.region, site.availability_zone)
            fields["region_id"], fields["availability_zone_id"] = region_id, zone_id
        renamed = "name" in fields and fields["name"] != current.name
        moved = placed and (fields["region_id"], fields["availability_zone_id"]) != (
            current.region_id,
            current.availability_zone_id,
        )
        node_ids = self.inventory.placements.node_ids_at([current.name]) if moved else []
        async with unique(self.adapter, SITE_NAME, fields.get("name"), exclude_id=as_id(id), skip=not renamed):
            with self.inventory.telemetry_agent_manager.bumping_revisions_for_nodes(node_ids):
                updated = await self._call_method(self.adapter.update, id, fields)
        return await self._enrich_data(updated)

    async def delete(self, id: str):
        result = await self._call_method(self.adapter.delete, id)
        return result

    async def filter_options(self) -> SiteFilterOptions:
        """The countries and cities that sites have, for the list's filters to offer."""
        return SiteFilterOptions(**distinct_values(self.adapter, {"country": Site.country, "city": Site.city}))

    @property
    def capabilities(self):
        return self.adapter.capabilities

    def path(self, capability):
        return self.adapter.path(capability)

    def http_verb(self, capability):
        return self.adapter.http_verb(capability)
