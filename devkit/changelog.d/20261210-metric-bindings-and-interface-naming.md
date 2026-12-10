---
kind: added
title: Where each metric comes from, and interfaces by name and identity
audience: developer
---
The YAML files under `acex_devkit/metrics/bindings/` say, per metric, which ping field, SNMP OID or MDT path gives it
on which vendor, OS or model; `BindingCatalog` reads and checks them, and `python -m acex_devkit.metrics` prints what
is covered. `SourceResolver` picks one source per node and metric. A driver names its ports through
`NetworkElementDriver.port_naming_class`, and `interface_naming(node)` turns a device's interface name into
`InterfaceIdentity` and back. `acex_devkit.models.oper` has the snapshots of the operational state API. Devkit now
depends on PyYAML.
