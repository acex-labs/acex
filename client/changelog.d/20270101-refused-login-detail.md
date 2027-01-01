---
kind: changed
title: A refused login says what the identity provider answered
audience: developer
---
When the identity provider refuses a service account's login, the
`httpx.HTTPStatusError` now carries its `error` and `error_description`, for
example `invalid_client: Invalid client or Invalid client credentials`, in place
of only the status line. The exception type is the same.
