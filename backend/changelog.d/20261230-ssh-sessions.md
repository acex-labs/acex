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
- The check of the key token reads the algorithm first: RS256, RS384, RS512,
  ES256 and ES384 are accepted (PS256 was listed and the library has none),
  the key is the one the token names by `kid` and of the kind the algorithm
  is made with, so a provider that lists an RSA key before its EC key works,
  and a token the library cannot read is a 401 and not a 500. A token must
  have an audience and an expiry, and an issuer that ends in a slash matches
  with or without it.
- The address of the device must be a plain IP address: an IPv6 address with
  an interface name (`fd00::1%eth0`) is refused with 409, as the text after
  the `%` went to Vault, the agent and the person's `ssh` as it was written.
- A node that cannot have a session (no SSH connection, no agent for its
  site) is answered before the person is asked to log in with their security
  key.
- At most 3 sessions wait for one agent and 8 for all agents, in threads of
  their own. Another request is answered with 503 before anything is signed,
  and the threads of the rest of the API are not used.
- Every session is audited also when it fails in a way nobody foresaw, and a
  key login of another person is audited as `ssh_session.refused` and logged.
  The line for an opened session is required, as the login of the proxy is:
  when the audit log cannot be written, the answer is 503 and the certificate
  is not handed out. A connection error of the message broker of the agents,
  such as a vhost that does not exist, is a 502 that says so.
- The lines of old sessions are removed by ACEX every hour, in a thread of its
  own, in batches and whether or not a session is opened. They used to be
  removed only from a successful opening.
