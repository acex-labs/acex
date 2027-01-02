# ACEX session proxy

The session proxy is where an SSH session to a device ends when the person opens it through ACEX with a stored login.
The person's `ssh` talks to the proxy, the proxy logs in to the device with the login that ACEX has stored for the node
(the person never sees it), and the lines the person types are written down in ACEX.

It is a service of its own and opt-in: without it, sessions are plain tunnels to the device, as before.

See `docs/guides/ssh-sessions.md` for how the parts fit together and how to set it up.

## Run

```
acex-session-proxy host-key --file /keys/host_key    # once; prints the line for ACEX_SSH_SESSIONS_PROXY_HOST_KEY
acex-session-proxy                                   # serve
```

The proxy logs in to ACEX as a service account (`ACEX_BASE_URL`, `ACEX_CLIENT_ID`, `ACEX_CLIENT_SECRET`) whose role
holds the permission `operations.session.serve`. The other settings are `ACEX_SESSION_PROXY_*`, see
`src/acex_session_proxy/settings.py`.

## Trying it on one computer

`ACEX_SESSION_PROXY_MODE=local` serves the person's `ssh` directly, without a broker and without TLS, and dials the
device itself. The session is named by the user name of the `ssh`:

```
ssh -p 8022 <session id>@127.0.0.1
```

It offers no protection: anyone who reaches the port and knows a session id can take the session. Use it on one
computer only. `dev/fake_api.py` is a small stand-in for the three routes of ACEX that the proxy calls, for trying it
without a full ACEX.

## Tests

```
poetry install
poetry run pytest
```
