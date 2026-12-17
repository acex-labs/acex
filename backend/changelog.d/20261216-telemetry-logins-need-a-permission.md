---
kind: security
title: Only accounts with a permission can read the logins telemetry uses
breaking: true
audience: admin
---
Any logged-in account could fetch a telemetry agent's config with its logins in the clear, and the Grafana datasource
with the login to InfluxDB. Both now need the permission `observability.secrets.reveal`.

If `ACEX_AUTHZ_MODE` is `enforce`, give that permission to the accounts of the **telemetry agent** and the **Grafana
sync** before you upgrade. Without it the telemetry agent gets no new config and the Grafana sync stops syncing.

The "View config" of a telemetry agent now also masks the SNMP communities the nodes are polled with.
