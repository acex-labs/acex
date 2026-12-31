---
kind: fixed
title: The API stops within seconds while tasks or chats are followed
---
A stop, or a reload in dev mode, waited for every open stream, such as a task
followed live, which could take minutes. It now waits at most
`ACEX_SERVER_GRACEFUL_SHUTDOWN_SECONDS` (10 by default). In dev mode the API
reloads only on changes to its own source, not to anything under the working
directory, such as a virtual environment a worker installs into.
