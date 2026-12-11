---
kind: added
audience: developer
title: Juniper Mist access points are a known platform
---
New `OS.juniper_mist`, with a version scheme (`JuniperMistVersions`) that accepts Mist access point firmware as the Mist dashboard reports it, for example `0.15.35064` and `0.2.13411`. Before this an access point could only be declared on `juniper_junos`, whose scheme rejects such versions. Versions compare by their numbers, so `0.2.13411` sorts before `0.12.27475`. Twenty models are declared under Juniper, so they are offered when an asset is created: `AP12`, `AP21`, `AP24`, `AP32`, `AP32E`, `AP33`, `AP34`, `AP41`, `AP41E`, `AP43`, `AP43E`, `AP45`, `AP45E`, `AP47`, `AP61`, `AP61E`, `AP63`, `AP63E`, `AP64` and `BT11`. They do not stack and declare no ports. NVD has no CPE product for Mist firmware, so CVE matching skips these assets. There is no driver for them.
