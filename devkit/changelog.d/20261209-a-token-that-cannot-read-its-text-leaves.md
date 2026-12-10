---
kind: fixed
audience: developer
title: A token that cannot read its text leaves the line unmatched
---
`Token.parse` may raise `ValueError` for text it cannot read. `Pattern.match` now treats that as no match, so the line is reported among the unmatched lines instead of the parse failing for the whole configuration. Before, any such token (for example an ACL wildcard mask that is not contiguous) raised out of `Mapper.parse`.
