---
kind: changed
title: An account without privileged access is a privilege failure
---
A login that ends at the `>` prompt, and a switch that does not enter configuration mode, now raise `PrivilegeFailed` and not a general driver error, so that ACEX reports them as a privilege level problem.
