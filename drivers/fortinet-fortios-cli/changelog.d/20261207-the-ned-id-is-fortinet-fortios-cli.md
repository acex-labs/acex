---
kind: changed
title: The Fortinet FortiOS driver's NED id is fortinet-fortios-cli
breaking: true
audience: admin
---
The driver is identified by `fortinet-fortios-cli` instead of its class name `FortiOSCLIDriver`. Assets and ZTP methods that used the old id are moved to it when the backend is upgraded. A collection agent or worker needs the new client to load it.
