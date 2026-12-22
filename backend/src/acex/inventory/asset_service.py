import inspect
from typing import Annotated, Literal

from acex.inventory.uniqueness import ASSET_SERIAL, as_id, require_text, unique
from acex.models import Asset, AssetClusterLink
from acex.models.node import Node
from acex.search.match import as_list, distinct_values, exact_any, quick_match
from acex.utils.identity import key_of
from acex_devkit.models.asset import AssetResponse, AssetUpdate
from acex_devkit.models.node_response import AssetRefType
from acex_devkit.models.os_version import OsVersionScheme
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select


class AssetFilterOptions(BaseModel):
    """The values the asset list can be filtered on: the ones assets have."""

    vendor: list[str]
    os: list[str]
    hardware_model: list[str]
    ned_id: list[str]


class AssetService:
    """Service layer för Asset business logic."""

    SORTABLE_COLUMNS = {
        "id": "id",
        "vendor": "vendor",
        "os": "os",
        "hardware_model": "hardware_model",
        "serial_number": "serial_number",
        "ned_id": "ned_id",
        "os_version": "os_version",
    }

    # What ``q`` is looked for in: the fields that identify an asset to a person,
    # i.e. what a picker shows as its title (vendor, model) and sublabel (driver, serial),
    # and the software the list shows for it (operating system and its version).
    SEARCHABLE_COLUMNS = (
        Asset.serial_number,
        Asset.hardware_model,
        Asset.vendor,
        Asset.ned_id,
        Asset.os,
        Asset.os_version,
    )

    def __init__(self, adapter, hardware_models):
        self.adapter = adapter
        # An asset entering the inventory enables its hardware model.
        self.hardware_models = hardware_models

    async def _call_method(self, method, *args, **kwargs):
        """Helper för att hantera både sync och async metoder."""
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        else:
            return method(*args, **kwargs)

    async def create(self, asset: Asset) -> AssetResponse:
        """Add an asset; 409 if its serial number is taken."""
        asset.serial_number = require_text(asset.serial_number, "serial_number")
        async with unique(self.adapter, ASSET_SERIAL, asset.serial_number):
            result = await self._call_method(self.adapter.create, asset)
        self.hardware_models.enable_for_asset(asset.hardware_model, enabled_by="inventory")
        return result

    async def get(self, id: str) -> AssetResponse:
        result = await self._call_method(self.adapter.get, id)
        return result

    async def query(
        self,
        vendor: Annotated[list[str] | None, Query()] = None,
        os: Annotated[list[str] | None, Query()] = None,
        hardware_model: Annotated[list[str] | None, Query()] = None,
        ned_id: Annotated[list[str] | None, Query()] = None,
        serial_number: str = None,
        assigned: bool | None = None,
        clustered: bool | None = None,
        limit: int = 100,
        offset: int = 0,
        sort: str | None = None,
        order: Literal["asc", "desc"] = "asc",
        q: str | None = None,
    ) -> PaginatedResponse[AssetResponse]:
        """List assets, filtered by the per-field params and/or ``q``.

        `vendor`, `os`, `hardware_model` and `ned_id` may each be given more than once: an asset matches a filter when
        it has any of its values. They match a whole value, ignoring case (`C9300` is not also `C9300-48P`);
        `serial_number` is matched as a part of the number.

        `assigned` is whether a node has the asset; `clustered` is whether the asset is a member of an asset cluster.

        ``q`` is one search text matched, case-insensitively as a contains, against
        serial number, hardware model, vendor and NED id. It narrows the result
        together with every other filter, and ``total`` counts only what matches.
        """

        query_filters = {"serial_number": serial_number} if serial_number is not None else {}

        extra_filters = []
        for column, given in (
            (Asset.vendor, vendor),
            (Asset.os, os),
            (Asset.hardware_model, hardware_model),
            (Asset.ned_id, ned_id),
        ):
            values = as_list(given)
            if values:
                extra_filters.append(exact_any(column, values))
        if assigned is not None:
            assigned_ids = select(Node.asset_ref_id).where(Node.asset_ref_type == AssetRefType.asset)
            if assigned:
                extra_filters.append(Asset.id.in_(assigned_ids))
            else:
                extra_filters.append(~Asset.id.in_(assigned_ids))
        if clustered is not None:
            member_ids = select(AssetClusterLink.asset_id)
            extra_filters.append(Asset.id.in_(member_ids) if clustered else ~Asset.id.in_(member_ids))
        text = (q or "").strip()
        if text:
            extra_filters.append(quick_match(text, self.SEARCHABLE_COLUMNS))
        sort_column = None
        if sort is not None:
            sort_column = self.SORTABLE_COLUMNS.get(sort)
            if sort_column is None:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid sort field '{sort}'. Valid: {sorted(self.SORTABLE_COLUMNS)}",
                )
        result = await self._call_method(
            self.adapter.query,
            filters=query_filters,
            extra_filters=extra_filters or None,
            limit=limit,
            offset=offset,
            sort=sort_column,
            order=order,
        )
        return PaginatedResponse(items=result["items"], total=result["total"], limit=limit, offset=offset)

    async def update(self, id: str, asset: AssetUpdate) -> AssetResponse | None:
        """Apply a partial update, checking any field pair that must agree.

        ``os_version`` is only meaningful against an ``os``, and a patch may
        carry either one alone - so the stored asset supplies whichever half is
        missing before the pair is checked.

        A changed ``serial_number`` must be free. One left as it is is not checked (the frontend sends every
        field), so an asset that already has a duplicate stays editable.
        """
        patch = asset.model_dump(exclude_unset=True)

        current = None
        if "serial_number" in patch or "os" in patch or "os_version" in patch:
            current = await self._call_method(self.adapter.get, id)
            if current is None:
                raise HTTPException(status_code=404, detail="Asset not found")

        serial = None
        serial_changed = False
        if "serial_number" in patch:
            serial = require_text(patch["serial_number"], "serial_number")
            serial_changed = key_of(serial) != key_of(current.serial_number)
            asset = asset.model_copy(update={"serial_number": serial})

        if "os" in patch or "os_version" in patch:
            os_value = patch.get("os", current.os)
            version = patch.get("os_version", current.os_version)
            if version is not None:
                scheme = OsVersionScheme.for_os(os_value)
                if scheme is None:
                    raise HTTPException(status_code=422, detail=f"no version scheme declared for {os_value}")
                try:
                    patch["os_version"] = scheme.check(version)
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                asset = asset.model_copy(update={"os_version": patch["os_version"]})

        async with unique(self.adapter, ASSET_SERIAL, serial, exclude_id=as_id(id), skip=not serial_changed):
            result = await self._call_method(self.adapter.update, id, asset)
        if "hardware_model" in patch:
            self.hardware_models.enable_for_asset(patch["hardware_model"], enabled_by="inventory")
        return result

    async def delete(self, id: str):
        result = await self._call_method(self.adapter.delete, id)
        return result

    async def filter_options(self) -> AssetFilterOptions:
        """The vendors, operating systems, models and drivers that assets have, for the list's filters to offer.

        Only values some asset has are given, so picking one never ends in an empty list.
        """
        return AssetFilterOptions(
            **distinct_values(
                self.adapter,
                {
                    "vendor": Asset.vendor,
                    "os": Asset.os,
                    "hardware_model": Asset.hardware_model,
                    "ned_id": Asset.ned_id,
                },
            )
        )

    @property
    def capabilities(self):
        return self.adapter.capabilities

    def path(self, capability):
        return self.adapter.path(capability)

    def http_verb(self, capability):
        return self.adapter.http_verb(capability)
