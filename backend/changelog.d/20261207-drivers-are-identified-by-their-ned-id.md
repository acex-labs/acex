---
kind: changed
title: Drivers are identified by their NED id, such as cisco-iosxe-cli
breaking: true
audience: admin
---
A driver is identified by the name it registers under (`cisco-iosxe-cli`, `cisco-ios-cli`, `cisco-smb-cli`, `juniper-junos-cli`, `fortinet-fortios-cli`, `waystream-ibos-cli`) instead of its class name. This is what an asset, an asset cluster and a ZTP method store as their driver, what `GET /api/v1/neds` lists and what `/api/v1/neds/{id}` takes. Stored drivers are moved to the new ids when the backend is upgraded.

The drivers are published under new names: `acex-driver-cisco-iosxe-cli` (was `acex-driver-cisco-ioscli`), `acex-driver-cisco-ios-cli` (was `acex-driver-cisco-ios-classic-cli`), `acex-driver-cisco-smb-cli` (was `acex-driver-cisco-business-cli`) and `acex-driver-juniper-junos-cli` (was `acex-driver-juniper-junoscli`). Cisco Business firmware is the OS `cisco_smb`, and assets on it are moved as well.

Collection agents and workers need the new client to find the drivers by their new ids.
