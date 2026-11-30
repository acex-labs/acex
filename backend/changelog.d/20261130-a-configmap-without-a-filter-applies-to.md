---
kind: fixed
title: A ConfigMap without a filter applies to every node
---
A ConfigMap that had no filter was never applied to any node, although the guide says a ConfigMap without filters applies to all of them. It now applies to every node. A ConfigMap in a git repository that belongs to a site still reaches the nodes of that site only.

The config builder, the reconcile function and the Config Translator now write `filters = None` with a comment into the ConfigMap they generate when no filter is chosen, so the code, or the merge request it is sent in, shows that it applies to every node.

Check any ConfigMap you have left without a filter: it starts to apply to every node the next time a configuration is compiled.
