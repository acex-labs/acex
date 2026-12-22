---
kind: changed
title: Every route of the API needs a permission
breaking: true
audience: admin
---
Every route now names the permission it needs, in pairs that read and write an
area (`nodes.read`, `nodes.write`, `ztp.read`, `ztp.write`, ...), so that your
identity provider decides who may call what, people, services and AI clients
alike. A few routes that only describe the installation or the caller take
any valid token (`/health`, `/changelog`, `/auth/permissions`, `/auth/me`).

`ACEX_AUTHZ_MODE` used to check only a few routes. It now checks every route
outside operations and workflows. **If you run it as `enforce`**, give your
roles the new permissions before you upgrade, or set it to `log` while you do
and read the log: a token without them is refused where it was let through.
`python -m acex.permissions keycloak` prints the client roles to import, and
the API FAQ lists what each part of ACEX needs.
