---
kind: changed
title: The AI assistant acts as itself, limited by your identity provider
breaking: true
audience: admin
---
With OIDC on, the assistant no longer uses the person's own token. It
exchanges it for one of its own client (RFC 8693) and calls ACEX with that, so
your identity provider decides what the assistant may do, at most what the
person may, and the audit log says it was the assistant.

**Set `ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID` and
`ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET` before you upgrade.** Without
them, and with OIDC on, the assistant answers no one (503). The client needs
standard token exchange (Keycloak 26.2 or later) and must be in the audience
of the web interface's tokens; the API FAQ shows how, under "What may AI do".
