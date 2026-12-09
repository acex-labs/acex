---
kind: fixed
title: An ACL entry with an irregular wildcard mask no longer breaks the read
---
An entry such as `permit 10.5.1.0 0.0.0.254` has a wildcard mask that ACEX cannot hold as a network. It made ACEX fail to read the configuration of the whole device, so the device had no compliance result. That entry is now left out and listed among the lines ACEX does not understand, and the rest of the configuration is read as before.
