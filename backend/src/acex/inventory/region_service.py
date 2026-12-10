import inspect

from acex.models.authorship import dump_with_audit
from acex.models.regions import Region, RegionBase
from acex.search.match import quick_match
from acex_devkit.models.pagination import PaginatedResponse
from acex_devkit.models.region import RegionResponse, RegionSiteInfo


class RegionService:
    def __init__(self, adapter, inventory=None):
        self.adapter = adapter
        self.inventory = inventory

    async def _call_method(self, method, *args, **kwargs):
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        else:
            return method(*args, **kwargs)

    async def _enrich_data(self, region):
        if region is None:
            return None
        data = dump_with_audit(region) if hasattr(region, "model_dump") else dict(region)
        sites = []
        if self.inventory and hasattr(self.inventory, "region_assignment_manager"):
            for a in self.inventory.region_assignment_manager.list_assignments_of(region.name):
                # A pattern again: the site `hq` is not `hq-2`, which may come first.
                result = await self.inventory.sites.query(name=a.site_name, limit=None)
                s = next((s for s in result.items if s.name == a.site_name), None)
                if s:
                    sites.append(
                        RegionSiteInfo(
                            name=s.name,
                            display_name=s.display_name,
                            city=s.city,
                            country=s.country,
                            latitude=s.latitude,
                            longitude=s.longitude,
                        )
                    )
        data["sites"] = sites
        return RegionResponse(**data)

    async def create(self, region: RegionBase) -> RegionResponse:
        result = await self._call_method(self.adapter.create, Region(**region.model_dump()))
        return result

    async def get(self, id: str) -> RegionResponse:
        result = await self._call_method(self.adapter.get, id)
        return await self._enrich_data(result)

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
            items = [await self._enrich_data(r) for r in result["items"]]
        else:
            items = [RegionResponse.model_validate(r) for r in result["items"]]
        return PaginatedResponse(items=items, total=result["total"], limit=limit, offset=offset)

    async def update(self, id: str, region: Region) -> RegionResponse | None:
        result = await self._call_method(self.adapter.update, id, region)
        return result

    async def delete(self, id: str):
        result = await self._call_method(self.adapter.delete, id)
        return result

    @property
    def capabilities(self):
        return self.adapter.capabilities

    def path(self, capability):
        return self.adapter.path(capability)

    def http_verb(self, capability):
        return self.adapter.http_verb(capability)
