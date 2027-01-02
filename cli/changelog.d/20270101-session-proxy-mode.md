---
kind: added
title: acex node connect uses the session proxy when the node has a stored login
---
`acex node connect NODE` opens the session in the session proxy when ACEX is set
up for it and the node has a stored login. You log in to nothing on the device:
the proxy uses the stored login, which you never see, and what you type is
written down in ACEX. The session lasts 30 minutes.

`--mode auto|tunnel|proxy` chooses. `auto` (the default) uses the proxy when it
can and the plain tunnel when it cannot. `--mode proxy` fails instead of
falling back to the tunnel.
