---
kind: changed
title: An account that cannot configure the switch is a privilege failure
---
A switch that does not enter configuration mode after the login and `enable` were accepted now raises `PrivilegeFailed` and not a general driver error, so that ACEX reports it as a privilege level problem.
