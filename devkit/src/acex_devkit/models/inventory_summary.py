"""How much of the inventory there is, and how its nodes divide: for the whole installation, or for the sites of a
region, an availability zone or a site."""

from pydantic import BaseModel


class Share(BaseModel):
    """How many nodes have one value of something; `value` None for those that have none."""

    value: str | None
    count: int


class PlaceCount(BaseModel):
    """A region's, an availability zone's or a site's share of the inventory."""

    name: str
    sites: int
    nodes: int


class SiteCount(BaseModel):
    """A site's nodes, and where the site is placed."""

    name: str
    region: str | None = None
    availability_zone: str | None = None
    nodes: int


class InventorySummary(BaseModel):
    """The counts of an inventory and its nodes' shares, most first. A node is counted by the asset it runs on, or,
    on an asset cluster, by the cluster's first asset; a node on no asset has vendor and OS None.

    Scoped to some sites, the regions and zones counted are those the sites are placed in, and the assets those the
    sites' nodes run on; unscoped, every region, zone and asset there is.
    """

    regions: int
    availability_zones: int
    sites: int
    nodes: int
    assets: int
    nodes_by_role: list[Share]
    nodes_by_vendor: list[Share]
    nodes_by_os: list[Share]
    nodes_by_admin_status: list[Share]
    nodes_by_provision_status: list[Share]
    per_region: list[PlaceCount]
    per_availability_zone: list[PlaceCount]
    per_site: list[SiteCount]
