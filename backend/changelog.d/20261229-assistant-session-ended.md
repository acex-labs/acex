---
kind: changed
title: The assistant says to log in again when your session has ended
---
When the session behind a person's token has ended at the identity provider
(idle, or logged out) while the token itself is still valid, the assistant
cannot act for them. It now answers 401, *Your session at the identity
provider has ended: log in again*, instead of a 403. Keep the session's idle
timeout longer than the access token's lifetime; the realm of the Docker
Compose setup now does (two hours against one).
