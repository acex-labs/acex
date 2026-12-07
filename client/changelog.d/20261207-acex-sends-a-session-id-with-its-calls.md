---
kind: added
title: Acex sends a session id with every call
audience: developer
---
Every call to the API carries the header `X-ACEX-Session`, so that the audit log and a bug report can tell what one
session did. `Acex()` makes a random id for each instance and keeps it; give your own with `Acex(session_id="...")`, 1
to 64 letters, digits, dots, dashes and underscores (anything else raises `ValueError`). `client.session_id` shows the
one in use. `session_id` may also be a function that is asked on every call and returns the id or `None`, for a server
that serves several people with one client. The header goes only to the API, not to another host a redirect leads to.
The command line tool starts a client for every command, so each command is a session of its own. Nothing changes for
a caller that does not care, and an API that does not record sessions ignores the header.
