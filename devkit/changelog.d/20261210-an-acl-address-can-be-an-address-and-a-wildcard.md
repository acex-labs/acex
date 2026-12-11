---
kind: added
audience: developer
title: An ACL address can be an address and a wildcard mask
---
`source_address` and `destination_address` of an IPv4 ACL entry now also take `AddressWildcard`, an address with a wildcard mask whose set bits are not one run at the end (`10.5.1.0 0.0.0.254`). A mask that is contiguous is still an `IPv4Network`; `acl_address(address, wildcard)` picks the right one. A driver whose syntax has no such pair must not write it (the iBOS driver leaves the entry out).
