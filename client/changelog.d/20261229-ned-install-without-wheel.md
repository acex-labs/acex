---
kind: fixed
title: Installing a NED the backend has no wheel of raises a clear error
audience: developer
---
`neds.install()` raises `AcexNedInstallError` before downloading anything when
the backend lists the NED without a `filename`.
