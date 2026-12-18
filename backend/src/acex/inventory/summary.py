"""How much of the inventory there is and how its nodes divide, counted by the database: the same few queries
whatever the size of the network, each answering one row per value rather than one per node."""

from collections import Counter
from enum import Enum
from typing import Annotated

from acex.models import Asset, LogicalNode, Node, Region, Site
from acex.models.asset import AssetClusterLink
from acex.models.regions import AvailabilityZone
from acex.placements import Placements
from acex.search.match import as_list, exact_any
from acex_devkit.models.inventory_summary import InventorySummary, PlaceCount, Share, SiteCount
from acex_devkit.models.node_response import AssetRefType
from fastapi import Query
from sqlalchemy import case, func
from sqlmodel import select


class InventoryTally:
    """The counts of one summary, in one session: of every node, or of the nodes at the sites in `scope`."""

    def __init__(self, session, placements: Placements, scope: list[str] | None):
        self.session = session
        self.placements = placements
        self.scope = scope

    def nodes(self, *columns):
        """The nodes in scope, each with its logical node: a node with none is in no site, and only unscoped."""
        statement = select(*columns).select_from(Node).outerjoin(LogicalNode, Node.logical_node_id == LogicalNode.id)
        return statement if self.scope is None else statement.where(exact_any(LogicalNode.site, self.scope))

    @staticmethod
    def text(value) -> str | None:
        return value.value if isinstance(value, Enum) else value

    @classmethod
    def shares(cls, counts: Counter) -> list[Share]:
        """Most first; values with as many in the order of their names."""
        return [
            Share(value=value, count=count)
            for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0] or ""))
        ]

    def shares_of(self, column) -> list[Share]:
        rows = self.session.exec(self.nodes(column, func.count(Node.id)).group_by(column)).all()
        return self.shares(Counter({self.text(value): count for value, count in rows}))

    def platforms(self) -> tuple[list[Share], list[Share]]:
        """The nodes by vendor and by OS: of the asset each runs on, or of its cluster's first asset."""
        first = (
            select(AssetClusterLink.cluster_id, func.min(AssetClusterLink.asset_id).label("asset_id"))
            .group_by(AssetClusterLink.cluster_id)
            .subquery()
        )
        on_cluster = (Node.asset_ref_type == AssetRefType.asset_cluster) & (first.c.cluster_id == Node.asset_ref_id)
        asset_id = case((Node.asset_ref_type == AssetRefType.asset, Node.asset_ref_id), else_=first.c.asset_id)
        statement = (
            self.nodes(Asset.vendor, Asset.os, func.count(Node.id))
            .outerjoin(first, on_cluster)
            .outerjoin(Asset, Asset.id == asset_id)
            .group_by(Asset.vendor, Asset.os)
        )
        vendors, systems = Counter(), Counter()
        for vendor, os, count in self.session.exec(statement).all():
            vendors[self.text(vendor)] += count
            systems[self.text(os)] += count
        return self.shares(vendors), self.shares(systems)

    def assets(self) -> int:
        """Every asset; scoped, those the nodes in scope run on, alone or in a cluster."""
        if self.scope is None:
            return self.session.exec(select(func.count(Asset.id))).one()
        alone = self.nodes(Node.asset_ref_id).where(Node.asset_ref_type == AssetRefType.asset)
        clustered = self.nodes(AssetClusterLink.asset_id).join(
            AssetClusterLink,
            (Node.asset_ref_type == AssetRefType.asset_cluster) & (AssetClusterLink.cluster_id == Node.asset_ref_id),
        )
        return len(set(self.session.exec(alone).all()) | set(self.session.exec(clustered).all()))

    def sites(self) -> list[SiteCount]:
        """Every site in scope with its nodes, and where it is placed; a site no node is at has none."""
        names = select(Site.name)
        if self.scope is not None:
            names = names.where(exact_any(Site.name, self.scope))
        nodes = dict(
            self.session.exec(
                self.nodes(LogicalNode.site, func.count(Node.id))
                .where(LogicalNode.site.is_not(None))
                .group_by(LogicalNode.site)
            ).all()
        )
        placed = {site: (region, zone) for site, region, zone in self.session.exec(self.placements.statement()).all()}
        counted = []
        for name in sorted(self.session.exec(names).all(), key=str.casefold):
            region, zone = placed.get(name, (None, None))
            counted.append(SiteCount(name=name, region=region, availability_zone=zone, nodes=nodes.get(name, 0)))
        return counted

    def places(self, sites: list[SiteCount], level: str, every: list[str]) -> list[PlaceCount]:
        """The sites and nodes of each region or zone (`level`), from its sites; `every` adds those with none."""
        counts = {name: [0, 0] for name in every}
        for site in sites:
            name = getattr(site, level)
            if name is not None:
                counts.setdefault(name, [0, 0])
                counts[name][0] += 1
                counts[name][1] += site.nodes
        return [
            PlaceCount(name=name, sites=s, nodes=n)
            for name, (s, n) in sorted(counts.items(), key=lambda i: i[0].casefold())
        ]

    def summary(self) -> InventorySummary:
        sites = self.sites()
        unscoped = self.scope is None
        regions = self.session.exec(select(Region.name)).all() if unscoped else []
        zones = self.session.exec(select(AvailabilityZone.name)).all() if unscoped else []
        per_region = self.places(sites, "region", regions)
        per_zone = self.places(sites, "availability_zone", zones)
        vendors, systems = self.platforms()
        return InventorySummary(
            regions=len(per_region),
            availability_zones=len(per_zone),
            sites=len(sites),
            nodes=self.session.exec(self.nodes(func.count(Node.id))).one(),
            assets=self.assets(),
            nodes_by_role=self.shares_of(LogicalNode.role),
            nodes_by_vendor=vendors,
            nodes_by_os=systems,
            nodes_by_admin_status=self.shares_of(Node.admin_status),
            nodes_by_provision_status=self.shares_of(Node.provision_status),
            per_region=per_region,
            per_availability_zone=per_zone,
            per_site=sites,
        )


class InventorySummaryService:
    def __init__(self, db_manager, placements: Placements):
        self.db = db_manager
        self.placements = placements

    def summary(
        self,
        region: Annotated[list[str] | None, Query()] = None,
        availability_zone: Annotated[list[str] | None, Query()] = None,
        site: Annotated[list[str] | None, Query()] = None,
    ) -> InventorySummary:
        """How much of the inventory there is and how its nodes divide: of everything, or of the sites the filters
        allow, as on the lists (a region is its sites, directly or through its zones; several values are any of
        them; names are whole, ignoring case)."""
        scope = self.placements.allowed(as_list(region), as_list(site), as_list(availability_zone))
        session = next(self.db.get_session())
        try:
            return InventoryTally(session, self.placements, scope).summary()
        finally:
            session.close()
