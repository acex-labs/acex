---
kind: fixed
title: The acex command starts again and works against the API
---
`acex` crashed on start since the client was rewritten, so no command could be used. It starts again, and the node
commands now call the API through the client, with its login, instead of without one.

`acex node show` takes a hostname that is the whole name before others that only contain it, so `core-1` is no longer
refused because `core-10` exists. It shows the node's primary management connection, and `acex node connect` uses the
primary one too. `acex node config diff` compares the desired and the observed configuration itself.

`acex asset list` and `acex logical-node list` show the columns that identify the object, not every field, and
`acex ned show` works again.

When a command cannot be carried out, `acex` now says why in one line and exits with code 1, instead of showing a
traceback: no context chosen, the server not reachable, not signed in, not allowed, not found, or a server error.
