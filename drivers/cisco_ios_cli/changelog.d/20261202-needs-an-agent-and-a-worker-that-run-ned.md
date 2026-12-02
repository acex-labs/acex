---
kind: changed
breaking: true
audience: admin
title: Needs an agent and a worker that run NED interface 3
---
The driver declares NED interface 3, because its actions use the action list that came with that interface. The collection agent and the worker released together with it run it.

An older collection agent does not install this version: it keeps the driver it already has and says why in its log, and an agent that has none reports the reason for each node. An older worker fails the job with the reason. Update the agents and the workers right after the API.
