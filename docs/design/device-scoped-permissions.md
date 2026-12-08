# Device-scoped permissions

Plan for limiting a permission to some of the devices, such as running operations only on the access switches in
region north. Nothing is implemented yet; this document is what the draft pull request is reviewed against.

## Why

A permission today says what a caller may do, never on which devices. `require_permission` checks that one of the
token's roles is the permission, a pattern that covers it (`operations.*`) or a bundle of `ACEX_AUTHZ_BUNDLES` that
holds it ([auth.py](../../backend/src/acex/api/auth.py), [permissions](../../backend/src/acex/permissions/__init__.py)).
Whoever holds `operations.apply` can patch every device in the installation.

## Decision: the identity provider says where, ACEX checks

All administration stays in the identity provider, as today. A role that limits a permission to some devices carries
the limit in its name, after an `@`. ACEX knows a role is limited because of the `@`, works out which devices that
covers and enforces it. ACEX gets no table, API or screen for grants.

The limit is written into the same role as the permission, never into a role of its own (`scope:region:north`).
Keycloak flattens composite roles into one list in the token, so a separate scope role would limit every permission
in the token, and one person with two roles would get one role's permission in the other role's region.

## Syntax

```
<permission or pattern>@<dimension>:<value>[,<dimension>:<value>...]

operations.apply@region:north
operations.*@site:sto-office1
operations.apply@region:north,role:access
```

- Dimensions: `region`, `site` and `role` (the logical node's role). All three exist in ACEX today.
- Within one role the conditions all have to hold (AND): `@region:north,role:access` is the access nodes in north.
  A dimension may appear once per role; `@site:a,site:b` could never match and is refused as a mistake.
- Several roles add up (OR): `nodes.read@region:north` and `nodes.read@region:south` give north and south, and
  nothing in west. Nothing is denied explicitly: what no role gives is not allowed.
- A role without `@` is global, as today, and wins over the limited ones for the same permission.
- A bundle of `ACEX_AUTHZ_BUNDLES` may list limited permissions too.
- Values are compared ignoring case, as the region and site filters of the lists are.

A composite role in Keycloak puts it together:

```
access-north  =  operations.inspect@region:north
                 operations.apply@region:north,role:access
```

### Regions are not boundaries by themselves

A site may belong to several regions (`SiteRegionAssignment`). A role limited to `region:north` covers every site in
north, including one that is also in west. Where regions are meant as security boundaries, a site should belong to
one region, or the roles should name sites.

## Which permissions can be limited

Only those about devices. `Permission` gets a flag, `scoped: bool`:

| Permission | Limited by |
|---|---|
| `operations.inspect`, `operations.apply`, `operations.execute` | the nodes of the run |
| `workflows.run` | the nodes a run targets, checked again at every step that picks nodes |
| `operations.runs.read`, `workflows.runs.read`, `workflows.runs.browse` | runs whose nodes are all covered |
| `nodes.read`, `nodes.write` (new, step 5) | the nodes themselves |

`@` on any other permission (`audit.read@region:north`) gives nothing and is logged as a misconfigured role. That is
safer than reading it as global.

`credentials.reveal` is not about devices and is not limited: a credential is not bound to a site or a region, and
it stays a global permission. `credentials.reveal@region:north` gives nothing.

## In ACEX

- `permissions_of(claims)` returns `permission → NodeScope` instead of a set of names.
- `NodeScope` is a class: everywhere, or a list of selectors (each a set of conditions).
  - `covers(node) -> bool`
  - `outside(nodes) -> list` for the error message
  - `where(statement)` adds the condition to a query on nodes, joined over site and region, so that lists and their
    counts and pages are right
- `require_node_access(name)` is a new dependency that returns the caller's `NodeScope` for the permission, or 403
  when the caller holds it nowhere. `require_permission` stays for routes that are not about devices.
- A node out of scope:
  - a single node read: 404, so that the caller cannot tell it exists
  - a write or an operation: 403, naming the nodes out of scope; a run with one such node is refused as a whole
- The modes of the permission groups apply (`off`, `log`, `enforce`). In `log`, nodes out of scope are logged and
  let through, so a rollout can show what would be refused before it is.
- The audit log records the decision with the scope the caller held.

Where a node is decides who may act on it, so changing where things are is a permission of its own, `sites.edit`:
"create, change and delete regions and sites, and decide which region a site and which site a node is in". It is
global: `sites.edit@…` gives nothing. It is needed to:

- create, change and delete regions and sites
- assign a site to a region and take it out again
- change the site a node is at

Sites, regions and a node's site are one permission because they guard one thing, which devices a scope covers:
whoever may put a site in another region can already move every node at it.

A limited `nodes.write` cannot move a node into or out of its scope; it changes everything about a node but where it
is.

There is no admin permission. A permission says exactly what it allows, and an administrator is a role made of them
in the identity provider, with the patterns that already work: `inventory-admin = inventory.*, sites.edit`,
`superadmin = *`.

## Keycloak

`python -m acex.permissions keycloak` gets `--scope region:north` (repeatable) and prints the limited client roles
for import, so that nobody types them by hand. ACEX logs a limited role whose region or site does not exist when it
first meets it. Keycloak cannot validate the names, and a misspelt role grants nothing.

A changed role takes effect when the token is refreshed.

## Steps

1. `NodeScope`, parsing `@` in `permissions_of` and bundles, `require_node_access`, `scoped` on `Permission`,
   the Keycloak export, and `sites.edit` on the routes for regions, sites, region assignments and a
   node's site.
2. Operations: render, apply, execute and the actions, checked on the node ids when the run is ordered.
3. Workflows: the nodes of a run when it starts and at every step that picks nodes.
4. Runs and jobs: the lists filtered, a single run 404 when not all its nodes are covered.
5. Reading the inventory: `nodes.read` and `nodes.write`, and everything derived from nodes (configurations, diffs,
   compliance, CVE, topology, search). This is the largest step and gets its own plan.

## Open questions

- A node's role is a dimension too (`@role:access`), so changing it also changes who may act on the node. Should it
  need `sites.edit` as well?
- Should a run whose nodes are only partly covered be visible, with the uncovered nodes left out, rather than 404?
- Does the collection agent's view of nodes need limiting, or do agents always hold global roles?
