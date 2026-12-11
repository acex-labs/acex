---
kind: changed
title: An ACL entry with an irregular wildcard mask is read and written back
---
An entry such as `permit 10.5.1.0 0.0.0.254` is now part of the configuration ACEX reads, instead of being listed among the lines it does not understand. It is compared with what you intend and written back as it is on the device.
