from acex.models.authorship import Authored
from acex_devkit.models.site import SiteBase as SiteSchema
from acex_devkit.models.site import SiteResponse
from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel


class SiteBase(SiteSchema, SQLModel):
    pass


class Site(SiteBase, Authored, table=True):
    # A site is placed in a region or in one of its availability zones, never both; the zone's region is the site's.
    __table_args__ = (
        CheckConstraint("region_id IS NULL OR availability_zone_id IS NULL", name="ck_site_one_placement"),
    )

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(default="", unique=True)
    region_id: int | None = Field(default=None, foreign_key="region.id")
    availability_zone_id: int | None = Field(default=None, foreign_key="availability_zone.id")


__all__ = ["SiteBase", "Site", "SiteResponse"]
