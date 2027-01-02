---
kind: added
title: Models for the session proxy and for what is typed in a session
audience: developer
---
`SshSessionRequest` has `mode`, and `SshSession` says which `mode` the session
got and the proxy's host key. New: `SshSessionAttach` and `SshSessionLogin` (what
the proxy is handed), `SshSessionRecord`, `SshSessionRecords` and
`SshSessionRecorded` (the typed lines), `SshSessionClose`, `SshSessionInfo`,
`SshSessionList`, `SshSessionCommand` and `SshSessionCommands`.
