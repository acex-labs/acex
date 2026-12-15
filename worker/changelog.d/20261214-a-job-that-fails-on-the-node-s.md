---
kind: added
title: A job that fails on the node's credentials is reported as such
---
When a handler raises `AuthenticationFailed` or `PrivilegeFailed`, the job is reported failed with the matching kind of failure, so that the UI can explain it.
