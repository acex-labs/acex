# Regions and availability zones

Plan for placing a site in at most one region, optionally through an availability zone. Nothing is implemented yet;
this document is what the draft pull request is reviewed against. It comes before the metrics query API, which
relies on every node having at most one region and one availability zone.

## Why

A site can belong to any number of regions today (`SiteRegionAssignment`, a many-to-many table keyed by names).
That makes everything that groups by region ambiguous:

- Telemetry renders one telegraf input per node *and region*, so a site in two regions is polled twice and its data
  is stored twice, once per `region` tag. A sum over the network counts it twice.
- A region filter on a list or on metrics, and a `@region:` scope of a device-scoped permission, can only mean "any
  of the site's regions". A region is never a boundary.

Several regions per site were partly used as a hierarchy (a site in both `norden` and `stockholm`). Fixed levels
express that without the ambiguity.

## Decision

```
region  1 ── * availability zone
region  1 ── * site          (placed directly in the region)
az      1 ── * site
```

- A site is placed in **nothing**, **a region** or **an availability zone** (AZ). Never in both a region and an AZ:
  a site points to its most specific level, and its region follows from the AZ. With one pointer the model cannot
  contradict itself.
- An AZ belongs to exactly one region; the region is required.
- Everything is optional. An installation without regions or AZs sees no difference.
- A site's **effective region** is `site.region` or `site.availability_zone.region`. Everything that reads regions
  (filters, scopes, topology, telemetry tags) uses the effective region.

| Site placed in | Effective region | Availability zone |
|---|---|---|
| nothing | – | – |
| region `norden` | `norden` | – |
| AZ `sto-1` (in `norden`) | `norden` | `sto-1` |

Fixed levels rather than a generic parent tree: each level is one value per node, so it becomes one tag in time
series data, one column in a query and one dimension of a scope, with plain equality and no expansion of a subtree.

## Sites always live in ACEX's database

`Inventory` could take sites from an integration plugin (`sites_plugin`) instead of the database. Nothing uses it,
and much already assumes sites are rows: the node list filters `LogicalNode.site` in SQL, and the device-scoped
permissions join node, site and region in SQL. The plugin is removed: sites are always rows in `site`. An external
source of sites, such as NetBox, becomes a sync into the database later, not a live proxy. Whether assets, logical
nodes and contacts should do the same is a decision of its own.

## Model

### Backend

- New table `availability_zone`: `id`, `name` (unique), `display_name`, `description`, `region_id` (FK, not null).
- `site` gets `region_id` and `availability_zone_id`, both nullable FKs, and a check constraint that at most one is
  set.
- References are ids in the database and names in the API, as the rest of the inventory. Renaming a region or an AZ
  then needs no rewrite of the sites.
- A site's effective region is `coalesce(site.region_id, availability_zone.region_id)`, one outer join.
- `site_region_assignment` is dropped.
- Deleting a region that has AZs or sites, or an AZ that has sites, is refused (409). Moving them is a deliberate
  act.

### Devkit

```python
class AvailabilityZoneBase(BaseModel):
    name: str
    display_name: str | None = None
    description: str | None = None

class AvailabilityZoneCreate(AvailabilityZoneBase):
    region: str                                   # the region's name
class AvailabilityZoneUpdate(BaseModel): ...      # all optional, region included
class AvailabilityZoneResponse(PersistedResponse, AvailabilityZoneBase):
    region: str
    sites: list[RegionSiteInfo] = []

class SiteCreate(SiteBase):
    region: str | None = None                     # placed directly in a region
    availability_zone: str | None = None          # placed in an AZ
```

`SiteCreate` and `SiteUpdate` refuse a site with both `region` and `availability_zone` set (422). `SiteUpdate` is
partial: setting one clears the other, and `null` clears the placement.

`SiteResponse` returns the effective values, so a client never has to resolve the AZ itself: `region` is the
effective region, `availability_zone` the AZ when the site is in one.

`RegionResponse` lists its AZs and all its sites, directly and through AZs, each with the AZ it is in.

## API

| Endpoint | Change |
|---|---|
| `GET/POST /inventory/availability_zones`, `GET/PATCH/DELETE /inventory/availability_zones/{id}` | new; the list filters on `region` |
| `/inventory/sites` | `region` and `availability_zone` on create, update and response; list filters `region` (effective) and `availability_zone` |
| `/inventory/regions` | response lists AZs and sites |
| `/inventory/region_assignments` | removed |

Lists that carry `regions: list[str]` today (nodes, logical nodes, topology nodes, software assets) get
`region: str | None` and `availability_zone: str | None` instead.

A `region` filter on any list (nodes, logical nodes, sites, compliance, topology) means the effective region. It
keeps today's matching (`site_names_in_region`): a part of a name matches every region that has it, a whole name
means that region and no other. The `availability_zone` filter matches the same way.

## Consumers to change

Everything that reads `SiteRegionAssignment` today moves to the effective region:

| Area | Files |
|---|---|
| Inventory | `region_assignment_manager.py` (replaced by `acex/placements.py`, which owns the region and AZ filters), `region_service.py`, `site_service.py`, `node_service.py`, `logical_node_service.py`, `inventory.py` |
| Topology | `scope.py`, `topology_service.py`; `TopologyNode.regions: list[str]` becomes `region` and `availability_zone` |
| Compliance | `compliance/service.py`, `routers/compliance.py` |
| Agents | `collection_agent_manager.py` and the telemetry agent manager: match rules on region use the effective region |
| Telemetry | `providers.py`: one component per node, tagged with `region` and `availability_zone` when set |
| AI ops | `web_ui_context.py` |
| Client | `region_assignments` resource removed; `availability_zones` resource added; site fields |
| Frontend | site create/edit picks a region or an AZ; region page lists AZs; new AZ list and page; every page reading `regions` as a list (nodes, logical nodes, topology, compliance, dashboard, search, agent match rules) |

Device-scoped permissions (`docs/design/device-scoped-permissions.md`, on its own branch) gains the dimension
`az` next to `region` and `site`, and its note that regions are not boundaries no longer applies.

## Migration

One migration in the branch:

1. Create `availability_zone`; add `site.region_id` and `site.availability_zone_id` with the check constraint.
2. For each site with assignments, set `region_id` to the region of its **oldest assignment** (lowest id).
3. Log every dropped assignment (site, region) in the migration output, so the operator can place those sites again
   by hand or create AZs for them.
4. Drop `site_region_assignment`.

No AZs are created by the migration.

## Unique names

Names are the identity of regions, AZs and sites in the API, but only the code enforces it today. The migration adds
a unique constraint on `region.name`, `availability_zone.name` and `site.name`. If duplicates exist, it stops
before changing anything and lists them, so they can be renamed first.

## Steps

1. Devkit models and backend tables, migration.
2. Site, AZ and region services and routers; filters on the effective region.
3. Topology, compliance, agents, telemetry providers, AI context.
4. Client.
5. Frontend (on `dev`, as frontend changes are).
