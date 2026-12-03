---
kind: fixed
title: Agent poll and acknowledgement times are sent as UTC with a Z
breaking: true
audience: admin
refs: ADO-378545
---
The times a collection agent and a telemetry agent last polled and acknowledged were sent without a time zone. They are now sent as UTC with a `Z`, also for times stored before. Update the web interface before or together with the API: an older web interface adds its own `Z` and then shows every agent as Offline. Do the same for a script of your own that adds the zone.
