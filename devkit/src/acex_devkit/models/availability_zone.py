from pydantic import BaseModel

from acex_devkit.models.base import PersistedResponse
from acex_devkit.models.region import RegionSiteInfo


class AvailabilityZoneBase(BaseModel):
    """A part of a region, such as a data centre or a power feed. A site is placed in a region or in one of its
    availability zones."""

    name: str
    display_name: str | None = None
    description: str | None = None


class AvailabilityZoneCreate(AvailabilityZoneBase):
    #: The name of the region the zone is in.
    region: str


class AvailabilityZoneUpdate(BaseModel):
    name: str | None = None
    display_name: str | None = None
    description: str | None = None
    region: str | None = None


class AvailabilityZoneResponse(PersistedResponse, AvailabilityZoneBase):
    region: str
    sites: list[RegionSiteInfo] = []
