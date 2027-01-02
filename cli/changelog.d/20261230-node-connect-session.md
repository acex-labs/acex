---
kind: changed
title: acex node connect opens a session through the agent of the node's site
breaking: true
---
`acex node connect NODE` asks ACEX for an SSH session, and runs `ssh` to the
device through the broker with a certificate that ACEX had signed for your key
for this session. You never see the address of the broker or the certificate.
ACEX asks for a second login with your security key each time: the CLI opens
the browser for it, once per session. Its redirect is the same as for the usual
login, `http://localhost:9876/callback`.

It uses a public key of `~/.ssh` (a key on a security key first), or the one
you give with `--key`. `--user` sets who you log in as on the device.
`--show-command` opens the session and prints the `ssh` command instead of
running it.

A node whose site has no agent cannot be reached this way: ACEX says so. Use
`--direct` to connect straight from your computer, which is what the command
did before.

`ssh` is told where the options end (`--`) before the address of the node, the
address must be a plain IP address, and the hop to the broker gives its address
in brackets, so an IPv6 device can be reached. The session id ACEX answers with
is used only if it is a session id. The advice to use `--direct` is also given
when the API has no sessions (404, 405, 503), and when there is no key in
`~/.ssh`.
