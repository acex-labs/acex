---
kind: fixed
title: Every encrypted value on a FortiGate is hidden in the stored configuration
---

ACEX hid the passwords and keys it knew by name and stored the rest as the
device printed them: the SIM PINs of the LTE modem, the modem passwords, the
IS-IS authentication passwords, the proxy password for FortiGuard, the PPK
secret of a local user and the inter-controller key among them. A FortiGate
encrypts a value with a new salt each time it prints its configuration, so
those lines also made an unchanged device look changed on every collection.
Every value the device marks as encrypted is now hidden, and a FortiGate that
has not changed gives the same stored configuration each time it is read.
