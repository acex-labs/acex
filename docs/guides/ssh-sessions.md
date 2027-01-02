# SSH sessions to devices behind a jumphost

`acex node connect <node>` opens a shell on a device that has no address you can reach, without an inbound port where the
device is. An agent on the jumphost of the site dials out to a broker. You connect to the broker, and the broker joins the
two. ACEX decides who may open a session to which device, and gets your key signed for that one session.

```
person ── acex CLI ── ACEX ──(signs as the person)── Vault
                        │
                        └── queue sessions.<agent> ── agent on the jumphost ── dials out ── broker
person ── ssh ── broker ── the agent's tunnel ── device
```

## What happens

1. The CLI sends your public key to `POST /api/v1/inventory/node_instances/{id}/ssh_sessions`, with your usual token.
2. ACEX wants a second login, made just now with your security key, at an identity provider that always asks for it
   (the key login). If the request holds none, it answers 401 with `error="key_login_required"` and says where to log in
   (`key_issuer`, `key_client_id`, `max_age`). The CLI opens the browser for that login, once, and sends the request
   again with the access token of the key login in the header `X-Acex-Key-Token`. That token is not kept.
3. ACEX checks the key token: the signature (keys from the issuer, the key the token names by `kid` and of the kind its
   algorithm is made with: RS256, RS384, RS512, ES256 or ES384), the issuer (with or without a slash at the end), the
   audience and the expiry, which the token must have, that it was made by the client of the key login (`azp`), that
   `auth_time` is no older than `..._KEY_MAX_AGE_SECONDS`, and that the email is the same as in your token and
   verified. A token that is too old, from another client or signed in another way is 401 again; one of another
   person is 403, and is written to the audit log (`ssh_session.refused`) and the log of ACEX.
4. ACEX finds the address of the device (the primary SSH management connection of the node) and the agent of its site
   (`ssh_session_agent`). The address must be a private IP address, written as one: an IPv6 address with an interface
   name (`fd00::1%eth0`) is refused. This is looked at before the key login of steps 2 and 3 is asked for, so that nobody is sent to
   use their security key for a node that cannot have a session.
5. ACEX logs in to Vault with the key token, as you, and asks it to sign your key for a new session id: one principal,
   the address of the device in an extension, valid for a short time. It ends the Vault login again when it has signed.
6. ACEX puts the certificate on the queue `sessions.<agent>` and waits for the agent to say that it is ready. Each
   waiting session holds a thread, so at most 3 wait for one agent and 8 in all, in threads of their own; another
   request is answered with 503 at once, before anything is signed, and the waits are counted until the agent has
   answered or the time is up.
7. You get the session id, the broker, the broker's host key and the certificate. The CLI runs `ssh` through the broker.
   The session ends when the certificate does.

ACEX holds no signing right. Vault signs as you, so what it signs is what your own policy there allows, and only for the
keys you have registered.

## Set it up

Nothing is on until all of these are set (the API says which are missing when someone tries).

| Setting | What it is |
|---|---|
| `ACEX_SSH_SESSIONS_BROKER` | `host:port` of the broker, handed to the person |
| `ACEX_SSH_SESSIONS_BROKER_HOST_KEY` | the broker's host key, `<type> <key>` |
| `ACEX_SSH_SESSIONS_TARGET_EXTENSION` | the extension of the certificate that holds the address as `ip:port`; the agent reads it |
| `ACEX_SSH_SESSIONS_KEY_ISSUER_URL` | the identity provider of the key login (`..._KEY_ISSUER_VERIFY`: `false` or a CA file) |
| `ACEX_SSH_SESSIONS_KEY_CLIENT_ID` | the client of the key login; only tokens made with it count |
| `ACEX_SSH_SESSIONS_VAULT_ADDR` | Vault (`..._VAULT_VERIFY`, `..._VAULT_NAMESPACE` if needed) |
| `ACEX_SSH_SESSIONS_VAULT_LOGIN_MOUNT` / `..._LOGIN_ROLE` | the JWT auth method and the role that takes the key token (mount default `jwt`) |
| `ACEX_SSH_SESSIONS_VAULT_SIGN_MOUNT` / `..._SIGN_ROLE` | the SSH secrets engine and the role that signs (mount default `ssh`) |
| `ACEX_SSH_SESSIONS_RABBITMQ_*` | the broker of the agents (`..._HOST`, `..._PORT`, `..._USER`, `..._PASSWORD`, vhost default `sessions`) |
| `ACEX_SSH_SESSIONS_REPLY_QUEUE_PREFIX` | the queue of an answer is `<prefix>.<session id>` (default `acex.reply`); see the permissions below |

Also: `..._KEY_MAX_AGE_SECONDS` (how old the key login may be, default 300), `..._KEY_REQUIRE_VERIFIED_EMAIL` (default
true), `..._CERTIFICATE_TTL_SECONDS` (default 600; the agent refuses a longer one) and `..._REPLY_TIMEOUT_SECONDS` (how
long to wait for the agent, default 30).

The identity provider of the key login (any OIDC provider; checked with Keycloak 26.8.3):

- A public client with the standard flow and PKCE (`S256`). Its redirect is the one the CLI uses:
  `http://localhost:9876/callback`.
- A login flow for that client that always asks for the password and then the security key, and does not let an
  existing browser session skip them (the CLI asks with `prompt=login` and `max_age`, but the flow is what makes it
  true).
- An audience mapper, so that `aud` holds the client's own id. `azp` is the client id already. The access token must
  carry `auth_time`, `email` and `email_verified`; the person has the same email here as in the tenant's identity
  provider.
- The user's profile is complete (first and last name), or Keycloak 26.8 stops the login to ask for it.

The client that people log in to ACEX with (the one the CLI uses) must allow the same redirect.

In Vault: a dedicated auth method of type `jwt`, configured with only `oidc_discovery_url` and `bound_issuer` (or
`jwks_url`). Do not reuse a mount that was set up for the browser login (one with `oidc_client_id` and a secret): a
role with `role_type=jwt` on it fails with `error configuring token validator: unsupported config type`. The role has
`role_type=jwt`, is bound to the audience and to the client of the key login (`bound_audiences`, `bound_claims` on
`azp`), and takes the person from the claim that names them in Vault (`user_claim`; ACEX itself compares `email`, so
both must be the same string for a person). If the people already have an identity in Vault, give it a second alias on
this mount with the same name, so that the policy on that identity applies to the login. A policy limits
`<ssh mount>/sign/<role>` to the keys a person has registered. The SSH secrets engine role has `key_type=ca`,
`allowed_users`, `allowed_extensions` with the extension above, no critical options and a `max_ttl` of at least the
setting. The key ID Vault puts in the certificate names the login, for the log of the agent.

The RabbitMQ login of ACEX in the vhost of the agents needs no more than this (checked on RabbitMQ 3.13.6, with the
default prefix `acex.reply`):

| Permission | Pattern | For |
|---|---|---|
| configure | `^acex\.reply\.` | the queue each request makes for the answer, `<prefix>.<session id>` |
| write | `^amq\.default$` | putting the job on `sessions.<agent>` through the default exchange |
| read | `^acex\.reply\.` | taking the answer |

The login may not look at the queue of an agent (RabbitMQ answers a declare of a queue that exists with "access
refused"), and ACEX then puts the job there without looking. A queue that does not exist is still answered with 503, and
an agent that does not answer with 504. The prefix is a setting (`..._REPLY_QUEUE_PREFIX`) for a login that may only make
queues of some name; a login that may not make the queue of the answer is told so, with the name, in a 502.

Each site names its agent: `ssh_session_agent` on the site (letters, digits, `-` and `_`). One agent serves every node of
the site.

The permission is `operations.session` and is checked with `ACEX_AUTHZ_OPERATIONS_MODE` (`log` first, then `enforce`).

## Run it in Docker

The API is the image built by `backend/Dockerfile` (from the root of the repository). It needs nothing but the settings
above, so it can be pointed at a Vault, a RabbitMQ and identity providers that already exist. With SQLite there is no
database to set up:

```
docker build -f backend/Dockerfile -t acex-api:ssh-sessions .
docker run --rm --name acex-api -p 8080:8080 -v acex-api-data:/data --env-file acex-api.env acex-api:ssh-sessions
```

`acex-api.env`:

```
ACEX_SERVER_HOST=0.0.0.0
ACEX_SERVER_PORT=8080
ACEX_DB_BACKEND=sqlite
ACEX_DB_NAME=data/acex.db
ACEX_CREDENTIALS_ENCRYPTION_KEY=<a Fernet key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">

# The identity provider people log in to ACEX with
ACEX_OIDC_ISSUER_URL=https://login.example/realms/tenant
ACEX_OIDC_AUDIENCE=acex

ACEX_AUTHZ_MODE=off
ACEX_AUTHZ_OPERATIONS_MODE=off

ACEX_SSH_SESSIONS_BROKER=broker.example:2222
ACEX_SSH_SESSIONS_BROKER_HOST_KEY=ssh-ed25519 AAAA...
ACEX_SSH_SESSIONS_TARGET_EXTENSION=<the extension the agent reads>
ACEX_SSH_SESSIONS_KEY_ISSUER_URL=https://login.example/realms/keys
ACEX_SSH_SESSIONS_KEY_CLIENT_ID=ssh-key-login
ACEX_SSH_SESSIONS_VAULT_ADDR=https://vault.example:8200
ACEX_SSH_SESSIONS_VAULT_LOGIN_MOUNT=jwt
ACEX_SSH_SESSIONS_VAULT_LOGIN_ROLE=acex-sessions
ACEX_SSH_SESSIONS_VAULT_SIGN_ROLE=session
ACEX_SSH_SESSIONS_RABBITMQ_HOST=mq.example
ACEX_SSH_SESSIONS_RABBITMQ_USER=acex
ACEX_SSH_SESSIONS_RABBITMQ_PASSWORD=<the password>
```

A new database is empty. A site with an agent, and a node with an SSH management connection (a private IP address),
are enough to try it; the Python client makes them (it logs in through the browser, like the CLI):

```python
from acex_client import Acex

inv = Acex("http://localhost:8080").inventory
asset = inv.assets.create(vendor="cisco", serial_number="SN1", os="cisco_iosxe", hardware_model="C9300", os_version="17.9.4")
inv.sites.create(name="hq", ssh_session_agent="site-a")
logical = inv.logical_nodes.create(hostname="sw1", role="switch", site="hq")
node = inv.node_instances.create(asset_ref_id=asset.id, asset_ref_type="asset", logical_node_id=logical.id)
inv.management_connections.create(primary=True, connection_type="ssh", target_ip="10.1.2.3", node_id=node.id)
```

The CLI runs on your own computer (`acex context` points it at the API), because the browser logins and the `ssh` that
follows happen there. Every name in the env file must resolve inside the container: use addresses it can reach.

## Use it

```
acex node connect core-1                  # opens a session and runs ssh through the broker
acex node connect core-1 --key ~/.ssh/id_ed25519_sk --user admin
acex node connect core-1 --show-command   # open the session and print the command
acex node connect core-1 --direct         # straight from this computer, without a session
```

Every session that gets as far as the agent is audited with who, the node, the session and how it went, also when it
failed in a way nobody foresaw (the log of ACEX then holds the error). The key and the certificate are not audited.
The line for an opened session is required: when the audit log cannot be written, the answer is 503 and the certificate
is not handed out, as for the login of the proxy.

| Answer | Why |
|---|---|
| 401 with `key_login_required` | there is no key login, or it is too old, or from another client: log in with the security key (the CLI does it) |
| 403 | no permission, a key login of another person or without a verified email, or Vault would not do it for you; the message says which |
| 409 | the node has no SSH connection with a private IP address, or its site names no agent |
| 502 | ACEX cannot get a certificate the agent accepts, cannot reach the identity provider of the key login, or the message broker of the agents refuses the connection (for example a vhost that does not exist): the message says which part |
| 503 | not set up, no agent listening for the site, the agent is full (`busy`), sessions are waiting for the agent already, or the audit log could not be written |
| 504 | the agent did not answer in time |

## Through the session proxy

A node that has a stored login (a `userpass` or `ssh_key` credential) can have its session end in the session proxy
instead of at the device. The proxy is a service of its own, in the image built from `session-proxy/Dockerfile`, and it
is off until you set it up. Nodes without a stored login, and every session where the proxy is not set up, keep the plain
tunnel above.

```
person ── ssh ── broker ──(mutual TLS)── session proxy ── asks ACEX for the session and the login
                    ▲                          │
                    └──(mutual TLS, one stream per session)──┘
                    │
                    └── the agent's tunnel ── device
```

What the person gets is the device's shell without ever seeing its login: the proxy logs in with the stored login, and
what the person types is written down in ACEX. The person's `ssh` goes to the proxy through the broker:
`ssh -o ProxyCommand="ssh -i <key> -o CertificateFile=<certificate> -W [%h]:%p <session>@<broker>" <session>@session-proxy`,
with the proxy's host key in its known hosts. The hop to the broker is a ProxyCommand and not `-J`, because OpenSSH gives
the options of the command line to the destination and none of them to a jump host. `acex node connect` does all of it.

### What happens

1. The request for a session is the same as for a tunnel, and takes `mode`: `auto` (default), `tunnel` or `proxy`. `auto`
   uses the proxy when `ACEX_SSH_SESSIONS_MODE_EXTENSION` and `ACEX_SSH_SESSIONS_PROXY_HOST_KEY` are set and the node has a
   stored login. `proxy` refuses to fall back to the tunnel.
2. ACEX signs the certificate as before, but for `ACEX_SSH_SESSIONS_PROXY_CERTIFICATE_TTL_SECONDS` (default 1800) and with
   one more extension: the one named by `ACEX_SSH_SESSIONS_MODE_EXTENSION`, with the value `proxy`. The broker reads it to
   send the person's first hop to the proxy instead of to the agent. ACEX keeps a row for the session.
3. The person's connection reaches the broker, which connects to the proxy over mutual TLS and writes one line,
   `SESSION-RELAY/1 <session id>`, before the person's SSH. The person's `ssh` is then served by the proxy. Nothing is
   asked of the person there: the broker has already checked the certificate, and the session id is what names the
   session.
4. When the person asks for a shell or a command, the proxy calls `POST /operations/ssh_sessions/{id}/attach` and gets
   who the session is for, the device and its login. It is answered once: a second connection for the same session is
   refused. ACEX audits `ssh_session.attached` and `credential.checked_out`, and gives the login out only if it could.
5. The proxy connects to the broker's internal listener over mutual TLS, writes the same line, and reads one line back:
   `OK`, or `ERR <reason>` (`bad request`, `session not found`, `session not attached`, `agent unreachable`). After `OK`
   the stream is a connection to port 22 of the device, through the agent. The proxy logs in to it over that stream.
6. The lines the person types are sent to ACEX (`/records`, at least once a second), and the proxy says why it ended
   (`/close`): `person_left`, `device_closed`, `certificate_ended`, `idle`, `record_failed`, `record_incomplete`,
   `input_too_early`, `attach_failed`, `device_login_refused`, `broker_error` or `proxy_stopping`.
7. The person's `ssh` exits with the status of the command when the device gives one. It exits with 0 when the device
   ends the session by itself (`exit`) or the person leaves, and with 255, as OpenSSH does when it has no status, for
   every end the proxy decides: a session ACEX refused, a login the device refused, a time that ran out, the record
   that could not be written. `ssh host 'command' && next-step` does not go on after a command that may never have run.

### What is written down, and what is not

- Each line the person finishes (Enter), and the command of `ssh host command`. Not what the device prints.
- Secrets in a line are replaced by `<REDACTED>` by rule: the word after `password`, `secret`, `community`,
  `psksecret`, a TACACS+/RADIUS `key`, and the keys of an SNMPv3 user. A secret in a form the rules do not know is kept.
- What is typed at a prompt that asks for a password, passphrase, secret, PIN or token is never kept, only
  `<hidden input>`. The proxy knows it by the prompt the device printed last.
- It follows what a person types, not what the device does with it. A line edited with tab completion is stored as it was
  typed. Cursor keys, backspace and Ctrl-A/E/K/U/W are followed. A line brought back with the keys that walk the
  history (arrow up and down, Ctrl-P and Ctrl-N), and maybe edited, is put together from the lines typed earlier in the
  same session and stored with `<recalled from history>` after it, for example `show version <recalled from history>`.
  The device may keep other lines than the ones the proxy has seen; a line from further back than that is stored as
  `<recalled from history>` alone.
- The proxy serves one shell or command on each connection. Port forwarding, agent and X11 forwarding, and SFTP are
  refused.
- What the person sends before the device is logged in to (a fast typist, a paste, a script piped into `ssh`) is held,
  up to 256 KiB, and given to the device when it is there, and it is written down like the rest. More than that ends
  the session with `input_too_early`.
- When a session is over and ACEX has not taken its last lines, the proxy tries again, a little longer apart each time,
  for 20 seconds. If they are still not taken, the session is closed with `record_incomplete`, so that it is not taken
  for a whole one.
- If the lines cannot be written down, the person is cut off: when the oldest line ACEX has not taken is more than 30
  seconds old, or the lines waiting are more than 64 KB (`ACEX_SESSION_PROXY_RECORD_WINDOW_SECONDS` and `..._BYTES`).
  The line that broke the window is not sent on to the device.
- A session ends when nothing has been typed for five minutes (`ACEX_SESSION_PROXY_IDLE_SECONDS`) and when its
  certificate ends. The person is warned a minute before. The broker cuts its end of the session when the certificate
  ends, a moment before the proxy's own timer runs out, so a connection that ends in the last five seconds is written
  down as `certificate_ended`, not as the device or the person leaving.
- The proxy does not check the host key of the device. The stream it logs in over goes to the device the node's address
  names, through the agent, and the proxy has no earlier key to compare with.

### Set it up

In ACEX, in addition to the settings above:

| Setting | What it is |
|---|---|
| `ACEX_SSH_SESSIONS_MODE_EXTENSION` | the extension of the certificate that says `proxy`; the broker reads it |
| `ACEX_SSH_SESSIONS_PROXY_HOST_KEY` | the proxy's host key, `<type> <key>` (`acex-session-proxy host-key` prints it) |
| `ACEX_SSH_SESSIONS_PROXY_CERTIFICATE_TTL_SECONDS` | how long a proxy session lasts (default 1800, at most 3600) |
| `ACEX_SSH_SESSIONS_RECORD_RETENTION_DAYS` | how long the typed lines are kept (default 90); ACEX removes older sessions every hour, in the background, a few hundred at a time |

Vault must let the role that signs add the extension named by `..._MODE_EXTENSION` (`allowed_extensions`) and issue
certificates of the longer time (`max_ttl`), and the agent's limit for the length of a certificate must allow it.

The proxy logs in to ACEX as a service account with the permission `operations.session.serve`, which is checked in every
mode of `ACEX_AUTHZ_OPERATIONS_MODE` (it is the permission to take a device's login). The dev realm has the client
`acex-session-proxy` and the realm role of the same name. Elsewhere, make a client with a service account and give it the
client role `operations.session.serve` of the ACEX client. A person's role does not cover it: `operations.*` and
`operations.session.*` hold `operations.session.review` and not `operations.session.serve`, which only its name,
`*.serve` and `*` hold. Whoever may read the sessions and what was typed needs `operations.session.review` (the role
`acex-admin` has it).

The proxy, as `ACEX_SESSION_PROXY_<NAME>` (see `session-proxy/src/acex_session_proxy/settings.py`):

| Setting | What it is |
|---|---|
| `ACEX_BASE_URL`, `ACEX_CLIENT_ID`, `ACEX_CLIENT_SECRET` | the service account of the proxy |
| `HOST_KEY_FILE` | its SSH host key; `acex-session-proxy host-key --file <path>` makes it and prints the public half |
| `FRONT_PORT` | where the broker connects (default 8022) |
| `FRONT_CERT_FILE`, `FRONT_KEY_FILE` | the proxy's server certificate, with the DNS name the broker connects to |
| `FRONT_CA_FILE`, `FRONT_ALLOWED_NAMES` | the CA the broker's certificate must come from, and the DNS names it may carry |
| `BROKER_HOST`, `BROKER_PORT`, `BROKER_SERVER_NAME` | the broker's internal listener, and the DNS name of its certificate |
| `BACK_CERT_FILE`, `BACK_KEY_FILE`, `BACK_CA_FILE` | the proxy's client certificate (with a DNS name the broker allows) and the CA of the listener |
| `DEVICE_LEGACY_ALGORITHMS` | also offer the old key exchanges and ciphers that older devices speak (default off) |

Both links are TLS 1.3. The certificate files are read again for every connection, so a renewed certificate is used
without a restart. A connection that closes before the TLS handshake, such as the health probe of an orchestrator on the
port, is logged at debug level and not as a warning. The proxy logs in to ACEX when it starts and stops if ACEX does not
answer, so an orchestrator that restarts it brings it up once ACEX is there. The proxy keeps nothing of its own (the typed lines are in ACEX), so more than one replica can run
behind a cluster service. A session ends if the replica that serves it restarts.

### Review

`GET /api/v1/operations/ssh_sessions` lists the sessions that went through the proxy (who, which node, when, why it
ended, how many lines) and `GET /api/v1/operations/ssh_sessions/{id}/commands` the lines. Both need
`operations.session.review` and are audited. Through the Python client:
`client.operations.ssh_sessions.sessions()` and `.commands(session_id=...)`.

| Answer of `attach` | Why |
|---|---|
| 403 | the caller lacks `operations.session.serve`, or is the person who opened the session |
| 404 | there is no such session |
| 409 | the session was taken already |
| 410 | the session ended or its certificate ran out |
| 503 | the audit log could not be written, so the login was not given out |

### Try it on one computer

`ACEX_SESSION_PROXY_MODE=local` serves the person's `ssh` directly and dials the device itself, with no broker and no TLS.
The session is named by the user name of the `ssh`. It offers no protection (anyone who reaches the port and knows a
session id can take the session) and is only for trying it. `session-proxy/dev/local-demo.sh` starts the proxy in local
mode with a mock device and a small stand-in for the three routes of ACEX, and stops them again:

```
poetry -C session-proxy install
session-proxy/dev/local-demo.sh
ssh -p 18022 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null demo@127.0.0.1    # in another terminal
```

The lines you type show up in the output of the script. The proxy's tests (`poetry run pytest` in `session-proxy`) run
the whole path on one computer, with a device, a broker and certificates made for the test.
