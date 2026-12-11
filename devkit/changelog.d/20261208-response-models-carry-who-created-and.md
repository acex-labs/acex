---
kind: added
title: Response models carry who created and last changed an object
audience: developer
---
`acex_devkit.models.base` has two new bases, `AuthoredByResponse` (`created_by`, `updated_by`) and `AuthoredResponse`
(those two and `created_at`, `updated_at`). Every field is optional and empty for a row that predates it, so a model of
this version reads an answer from an older backend.

They are on the responses of sites, regions, availability zones, contacts, assets, asset clusters, logical nodes, credentials, management
connections, collection agents and telemetry agents. `NodeListItem` and `NodeInstance` carry the two `by` fields.
`AssetClusterRowResponse` and `LogicalNodeRowResponse` are the cluster and the logical node as a list, create or edit
returns them, without the assets, or the region and availability zone, that reading one looks up.

The fields are columns of the backend's tables and not fields of its models, so `Response(**row.model_dump())` leaves
them out. Build a response with `Response.model_validate(row)`.
