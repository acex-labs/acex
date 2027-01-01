---
kind: added
title: An SSH session can end in a session proxy that uses the stored login
audience: admin
---
A session to a node that has a stored login (a `userpass` or `ssh_key`
credential) can end in the new session proxy instead of at the device. The
person's `ssh` talks to the proxy, the proxy logs in to the device with the
stored login, which the person never sees, and the lines the person types are
written down in ACEX with the secrets in them replaced. Nodes without a stored
login keep the plain tunnel.

- `POST /inventory/node_instances/{id}/ssh_sessions` takes `mode`: `auto` (the
  default), `tunnel` or `proxy`. `auto` uses the proxy when
  `ACEX_SSH_SESSIONS_MODE_EXTENSION` and `ACEX_SSH_SESSIONS_PROXY_HOST_KEY` are
  set and the node has a stored login, and the tunnel otherwise. The answer
  says which one it was, and holds the proxy's host key.
- The certificate of a proxy session lasts
  `ACEX_SSH_SESSIONS_PROXY_CERTIFICATE_TTL_SECONDS` (default 1800; a tunnel's
  stays 600) and carries the extension named by
  `ACEX_SSH_SESSIONS_MODE_EXTENSION` with the value `proxy`.
- The routes of the proxy, `POST /operations/ssh_sessions/{id}/attach`,
  `/records` and `/close`, need the new permission `operations.session.serve`,
  which is checked in every mode of `ACEX_AUTHZ_OPERATIONS_MODE` and answered
  with 503 when no login is set up. `attach` hands the login of the device over
  once, for one session, and is audited as `ssh_session.attached` and
  `credential.checked_out`. The person who opened the session cannot take it.
  No role a person holds for an area covers `operations.session.serve`:
  a beginning such as `operations.*` or `operations.session.*` never covers a
  permission that ends in `.serve`, only its name, `*.serve` and `*` do.
- `GET /operations/ssh_sessions` and `.../{id}/commands` list the sessions and
  the lines typed in them. They need the new permission
  `operations.session.review` and are audited. The lines are kept
  `ACEX_SSH_SESSIONS_RECORD_RETENTION_DAYS` days (default 90).
- New tables `ssh_session` and `ssh_session_command`, from one migration.
- The dev realm has the service account `acex-session-proxy` for the proxy.
  Elsewhere, make one and give it `operations.session.serve`.
- The proxy is its own service, see `docs/guides/ssh-sessions.md`.
