---
kind: added
title: Add platforms to fetch CVEs for besides the inventory
---
`POST /cves/targets` adds a CPE product, such as `cpe:2.3:o:cisco:ios_xe_sd-wan`,
to those CVEs are fetched for, and `DELETE /cves/targets?cpe=…` removes one
that was added. The platforms the inventory runs follow the inventory and
cannot be removed. `GET /cves/targets` says where each comes from and who
added it. Adding and removing are written to the audit log.
