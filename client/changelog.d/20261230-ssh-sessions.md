---
kind: added
title: Open an SSH session to a node, and log in with the security key when asked to
audience: developer
---
`client.inventory.node_instances.open_ssh_session(id, public_key)` asks for a
session to a node. An API that wants a second login with the security key
answers with `key_login_required`: the client raises `AcexKeyLoginRequired`,
which holds the identity provider, the client and the age it asked for, and
`open_ssh_session` makes the person log in there once and asks again with the
token of that login in `X-Acex-Key-Token`. `AuthProvider.key_login()` does the
login; only the browser login (`AuthorizationCodeAuth`) can, and the token it
gets is not kept. `RestClient.request()` takes `headers`.

The header `X-Acex-Key-Token` goes to the API only: when a redirect leads to
another host it is taken off, as `X-ACEX-Session` already was.
