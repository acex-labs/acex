---
kind: added
title: A failed job can carry the kind of failure
---
`JobFailure` names two kinds, `authentication_failed` and `privilege_failed`. `JobUpdate`, `JobResponse` and `NodeResponse` have an `error_category` that is only set with a failed job.
