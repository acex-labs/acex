---
kind: added
title: The ACEX session proxy
audience: admin
---
A new service, and an image of its own, that ends an SSH session at ACEX instead
of at the device. The person's `ssh` reaches it through the broker over mutual
TLS, it asks ACEX for the session and the login of the device (once), logs in
to the device through the broker and the agent, and relays the session. What is
typed is written down in ACEX line by line, with secrets in the line replaced
and nothing kept of what is typed at a password prompt. If the lines cannot be
written down for 30 seconds (or 64 KB), the session ends. What the person sends
before the device is logged in to is held and given to it, and the last lines
of a session are tried again for 20 seconds; a session whose last lines were
not taken is closed with the reason `record_incomplete`.

It opens no port of its own to the devices, is off until a broker is set up to
send sessions to it, and asks for nothing from a node that keeps the plain
tunnel. Setup: `docs/guides/ssh-sessions.md`.
The person's `ssh` exits with the status of the device when it gives one, with
0 when the device ends the session by itself or the person leaves, and with 255
when the proxy ended the session (refused, a login the device refused, a time
that ran out, the record): `ssh host command && next-step` no longer goes on
after a command that may never have run.
