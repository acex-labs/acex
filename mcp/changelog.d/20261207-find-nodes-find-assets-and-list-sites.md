---
kind: changed
title: find_nodes, find_assets and list_sites match whole values
---
When an AI assistant asks for nodes, assets or sites with a site, role, vendor, OS, model, city or country, the value now has to be the whole value, in any case. Asking for `ios` no longer finds `cisco_iosxe` assets, so the tools now tell the assistant to give the whole value, such as `cisco_iosxe`, and where the names come from.
