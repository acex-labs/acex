---
kind: fixed
title: A FortiGate that cut its configuration short is read whole
---

Some units ended `show full-configuration` part-way through, and the node
failed with "The configuration does not end where a configuration ends".
ACEX now asks the device for a terminal when it reads it. Nothing has to be
changed on the device.
