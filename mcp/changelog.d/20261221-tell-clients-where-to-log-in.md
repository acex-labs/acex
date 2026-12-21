---
kind: added
title: AI clients can log in to the MCP server by themselves
audience: admin
---
Set `ACEX_MCP_PUBLIC_URL` to where clients reach the server, and it tells a
client without a token where to log in (OAuth protected resource metadata), so
that Claude, Cursor and the like start the login with PKCE themselves. The
client needs the client id `acex-mcp`. Without the setting, a client brings its
own token as before.
