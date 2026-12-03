---
kind: fixed
title: Reversible secrets are masked in Junos configurations
audience: admin
---
Some secrets were stored and returned as the device printed them, among them SNMPv3 keys and passwords, the password of the configuration archive and the value of an NTP key. They are now masked, and so is any `$9$` or `$8$` value wherever it stands.

Configurations stored before the upgrade are not changed, so change the secrets that could be read there. A node with such a line is stored as a new version at its first collection after the upgrade.
