---
kind: added
title: SNMPv3 users on a FortiGate
---

ACEX now reads the SNMPv3 users of a FortiGate, compares them and writes them
with a patch: the security level, and the authentication and privacy protocols
and passwords. With prune, a user that is not declared is deleted.

The passwords are hidden in the stored configuration, so a declared user counts
as present when the FortiGate has one by that name, and a changed password is
not noticed. A user with a protocol FortiOS does not have (3DES, AES-192) is
not written. The hosts a user may notify are added on the FortiGate.
