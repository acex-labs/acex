---
kind: added
title: A worker can log in with a private key instead of a secret
audience: admin
---
Set `ACEX_CLIENT_KEY_FILE` to a PEM private key in place of
`ACEX_CLIENT_SECRET`, when the identity provider holds the service account's
certificate. The worker's startup message now names both ways to log in.
