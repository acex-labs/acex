---
kind: added
title: IPsec tunnels and tunnel interfaces in the configuration
---

The configuration can now hold IPsec tunnels. `ipsec.tunnels` holds each tunnel
by name with its key exchange (`ike`: IKE version, local interface, peer
address, pre-shared key, proposals and Diffie-Hellman groups) and its traffic
settings (`child`: proposals, Diffie-Hellman groups and whether it negotiates
by itself). Vendor settings go in the tunnel's augments.

An interface can be of the new type `tunnel`. It carries the address of each
end and points at its tunnel with `ipsec_tunnel`. Drivers that cannot write
tunnels leave both out and render the rest.
