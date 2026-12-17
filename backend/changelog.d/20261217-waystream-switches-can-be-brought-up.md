---
kind: added
title: Waystream switches can be brought up with ZTP
---

A new ZTP method, `waystream_ibos_bootp`, for Waystream iBOS. A switch that boots from the network asks for its
configuration with BOOTP or DHCP and downloads a plain iBOS configuration from ACEX over HTTP. The configuration
gives it the method's bootstrap login with admin privilege and turns on SSH, so discovery can read the serial number
and model and the rest of ZTP works as for any other method. Choose the Waystream iBOS driver and set the bootstrap
login under ZTP > Methods, and map the vendor class the switch sends to the method.

Upgrade the workers together with the backend: a worker with an older devkit does not know the method and fails the
discovery job with a validation error.

How the switch reads the boot file name is not checked on a switch yet. A bootstrap login with a space or a line break
is refused, since it would add commands to the configuration.
