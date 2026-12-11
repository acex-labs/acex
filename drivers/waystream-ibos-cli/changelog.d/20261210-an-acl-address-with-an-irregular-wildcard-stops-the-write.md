---
kind: changed
title: An ACL address with an irregular wildcard mask stops the write
---
iBOS writes an ACL address as a prefix. An address with a wildcard mask that is not a prefix, such as `10.0.1.1 0.0.255.0`, has no line here. ACEX now refuses to write the configuration and says which address, instead of leaving the entry out, which would change what the list lets through.
