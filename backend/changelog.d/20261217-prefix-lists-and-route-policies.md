---
kind: added
title: Prefix lists and route policies
---

`PrefixList` and `PrefixListEntry` declare a list of IPv4 prefixes: each entry has a
`sequence`, an `action` (`permit` or `deny`), a `prefix`, and `ge` and `le` to
match the longer prefixes inside it. `RoutePolicy` and `RoutePolicyStatement`
declare a route policy, which FortiOS and Cisco call a route map. A statement
matches a route on a prefix list (`match_prefix_list`), an interface
(`match_interface`), a `match_tag` or a `match_metric`, and sets its
`set_local_preference`, `set_metric`, `set_tag`, `set_weight` or `set_next_hop`.

An entry or a statement is named by its sequence number unless it is given a
`name`. Only the FortiOS driver writes them so far.
