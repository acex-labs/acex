---
kind: added
title: Describe an IPsec tunnel and its tunnel interface
---

`IpsecTunnel` describes a tunnel: the key exchange (IKE version, local
interface, peer, pre-shared key, proposals, Diffie-Hellman groups) and the
traffic settings (`child`). `Tunnel` is the interface that carries it, with the
address of each end, and points at its tunnel with `ipsec_tunnel`.

Both check what they are given when the ConfigMap runs, and report every problem
at once instead of the first: a missing setting, an unknown IKE version, a peer
that is not an IP address, a pre-shared key that is too short, a proposal that
names no integrity algorithm, an algorithm that needs IKE version 2, a
Diffie-Hellman group that does not exist, a value listed twice, and addresses
that are not IPv4 with a prefix length or are the same at both ends.

A reference to a component that was never added now says which component it
points at and that it is missing, instead of failing with a bare key error.

The Components page of the API lists `IpsecTunnel` and `Tunnel`, but its builder
shows only the name of a tunnel for now: the nested `ike` and `child` settings
are set in a ConfigMap.
