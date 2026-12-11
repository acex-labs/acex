from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse, PersistedResponse


class RegionBase(BaseModel):
    name: str = Field(default="")
    display_name: str | None = None
    description: str | None = None


class RegionSiteInfo(BaseModel):
    name: str
    display_name: str | None = None
    city: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    #: The availability zone the site is in; None for a site placed directly in the region.
    availability_zone: str | None = None


class RegionZoneInfo(BaseModel):
    id: int
    name: str
    display_name: str | None = None
    description: str | None = None


class RegionCreate(RegionBase):
    pass


class RegionUpdate(BaseModel):
    name: str | None = None
    display_name: str | None = None
    description: str | None = None


class RegionResponse(PersistedResponse, RegionBase, AuthoredResponse):
    availability_zones: list[RegionZoneInfo] = []
    #: Every site in the region, directly and through its availability zones.
    sites: list[RegionSiteInfo] = []
