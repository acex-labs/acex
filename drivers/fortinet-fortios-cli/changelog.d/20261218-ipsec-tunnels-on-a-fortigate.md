---
kind: added
title: IPsec tunnels on a FortiGate
---

ACEX now reads the IPsec tunnels of a FortiGate, compares them and writes them
with a patch: phase 1 (IKE version, local interface, peer, pre-shared key,
proposals, Diffie-Hellman groups), phase 2 (proposals, Diffie-Hellman groups and
auto-negotiate) and the tunnel interface with the address of each end. A change
sends only the lines that differ. A new tunnel is sent as phase 1, phase 2 and
the interface in that order. With prune, a tunnel that is not declared is removed
with its phase 2 first, which also removes its interface.

What FortiOS would refuse is caught before a single line is sent, and all the
problems are listed together: a tunnel name over 15 characters, two tunnels to
the same peer on the same interface, a tunnel interface that points at no tunnel
or is not named after its tunnel, a tunnel that is not in the configuration, and
an interface written alone for a tunnel the device does not have.

Limits:

- The pre-shared key is hidden when the configuration is read, so a changed key
  shows no difference and is not sent. Change a key on the device for now.
- The local interface is checked by the FortiGate. A name that does not exist
  leaves nothing behind, but the apply reports the error.
- The phase 2 is named after its tunnel (`<tunnel>-Phase2`) and a tunnel has one.
  A phase 2 with another name is listed as not read.
- Peer type and net-device are not written. The FortiOS 7.2 defaults are what
  the tunnels are normally set to.
