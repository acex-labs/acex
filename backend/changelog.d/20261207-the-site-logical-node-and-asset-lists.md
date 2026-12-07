---
kind: added
audience: developer
title: The site, logical node and asset lists take several values for a filter
---
`GET /api/v1/inventory/sites` accepts `city`, `country` and `region` more than once, `GET /api/v1/inventory/logical_nodes` accepts `role`, `site` and `region`, and `GET /api/v1/inventory/assets` accepts `vendor`, `os`, `hardware_model` and `ned_id`, as in `?country=Norway&country=Sweden`. A row is listed when it has any of the values of a filter, and the filters still narrow each other and `q`.

Each list also has a `filter_options` route, `/sites/filter_options`, `/logical_nodes/filter_options` and `/assets/filter_options`, that gives the countries and cities, the roles, or the vendors, operating systems, models and drivers that exist, for a filter to offer.
