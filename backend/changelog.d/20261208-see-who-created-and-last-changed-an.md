---
kind: added
title: See who created and last changed an object, and when
---
Assets, asset clusters, sites, regions, availability zones, contacts, logical nodes, credentials, collection agents, telemetry agents and
management connections now record who created them, who last changed them and when. Nodes record who, next to the
times they already had. The API returns `created_by`, `updated_by`, `created_at` and `updated_at` with each of them.

The name is the user of the token, or the service account of a client. It is `anonymous` when a request has no identity,
which is how devices reach the ZTP routes, and `system` when ACEX itself creates the object.

Only a change counts. Saving an object with the values it already has does not, and neither does what agents and ZTP
write as part of their work, such as an agent fetching its manifest or a node's provisioning status moving on.
Objects that exist already have no creator and no creation time to show. The first change to one gives it a name and a
time for the last change.
