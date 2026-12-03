---
kind: added
audience: developer
title: Allowed and ValueRange say what a model field takes, for the docs
---
Mark a field with `Annotated[AttributeValue[str] | None, Allowed("udp", "tcp")]` or `ValueRange(1, 10)` to have the component catalog document its values, without validating them. Use a `Literal` or an `Enum` when the field should reject other values. The spanning tree mode, the hold count, MST instance id and max hops, the direction of an ACL on a line, the transport of a log server, the ACL action, duplex, the password hash type and the sFlow DSCP are marked.
