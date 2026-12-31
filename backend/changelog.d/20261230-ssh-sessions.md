---
kind: added
title: Open an SSH session to a node through the agent of its site
audience: admin
---
`POST /api/v1/inventory/node_instances/{id}/ssh_sessions` opens a short SSH
session to a device that sits behind a jumphost, without any inbound port at
the customer. The person sends their public key. ACEX signs it for this one
session, as the person, with the address of the device inside the certificate,
and puts the certificate on the queue of the agent that reaches the node's
site. The answer holds the session, the broker, the broker's host key and the
certificate. The session ends when the certificate does.

- A site names its agent in `ssh_session_agent`. One agent serves every node of
  the site. A new migration adds the column.
- The new permission `operations.session` (sensitive, checked with
  `ACEX_AUTHZ_OPERATIONS_MODE`) is needed. Give it to the people who may open
  sessions.
- The person must have made a second login just now, with their security key,
  at an identity provider that always asks for it. The request without one is
  answered with 401 and `key_login_required`, which says where to log in, and
  the CLI sends the request again with the token of that login in
  `X-Acex-Key-Token`. ACEX checks its signature, issuer, audience, client,
  age and that its email is the caller's, and logs in to Vault with it. Nothing
  is exchanged, so the identity providers need no trust in each other.
- ACEX holds no signing right of its own: Vault signs as the person, so the
  keys a person has registered there are the only ones it signs for.
- The RabbitMQ login of ACEX needs no more than configure and read on the queue
  of the answer and write to the default exchange; it need not be able to see
  the queue of an agent. The name of the answer queue has a setting,
  `ACEX_SSH_SESSIONS_REPLY_QUEUE_PREFIX`.
- Off until `ACEX_SSH_SESSIONS_*` is set; see `docs/guides/ssh-sessions.md`.
