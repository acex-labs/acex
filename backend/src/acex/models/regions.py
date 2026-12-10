from acex.models.authorship import Authored
from acex_devkit.models.availability_zone import AvailabilityZoneBase as AvailabilityZoneSchema
from acex_devkit.models.region import RegionBase as RegionSchema
from acex_devkit.models.region import RegionResponse, RegionSiteInfo
from sqlmodel import Field, SQLModel


class RegionBase(RegionSchema, SQLModel):
    pass


class Region(RegionBase, Authored, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(default="", unique=True)


class AvailabilityZone(AvailabilityZoneSchema, Authored, SQLModel, table=True):
    __tablename__ = "availability_zone"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True)
    region_id: int = Field(foreign_key="region.id")


__all__ = [
    "AvailabilityZone",
    "RegionBase",
    "Region",
    "RegionResponse",
    "RegionSiteInfo",
]
