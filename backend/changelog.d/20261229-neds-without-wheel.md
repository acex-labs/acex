---
kind: fixed
title: The list of NEDs no longer fails when one has no wheel
---
`GET /api/v1/neds` answered 500 when a NED had no wheel to hand out, such as
one installed from source in development or one that could not be loaded. It
lists it with `filename` null instead, and a worker that is asked to install
such a NED says why it cannot.
