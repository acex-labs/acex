---
kind: fixed
title: The default VLANs 1 and 1002-1005 are no longer read from the switch
---
VLAN 1 and VLANs 1002 to 1005 (fddi-default, token-ring-default, fddinet-default and trnet-default) exist on every switch and cannot be deleted. They were read from `show vlan brief` like any other VLAN, so a plan run with prune listed them as VLANs to remove. The switch answers each `no vlan` with "Default VLAN may not be deleted", ACEX does not treat that as a failure, and the run then ended as residual every time. They were also counted as undeclared components in the compliance summary, though not against the score. They are now left out of what is read from the switch.
