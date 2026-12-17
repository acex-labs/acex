---
kind: added
title: Prefix lists and route policies are in the composed configuration
---

`ComposedConfiguration.routing_policy` is a `RoutingPolicy` with `prefix_lists`
and `policies`, in `acex_devkit.models.routing_policy`. A `PrefixListAttributes`
holds `entries` (`PrefixListEntryAttributes`: `sequence`, `action`, `prefix`,
`ge`, `le`), and a `RoutePolicyAttributes` holds `statements`
(`RoutePolicyStatementAttributes`). A statement names its prefix list and its
interface as `Reference`s, and `prefix` and `set_next_hop` are strings, like the
addresses of the static routes. An entry and a statement are identified by their
`sequence`.
