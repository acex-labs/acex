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
3. ACEX checks the key token: the signature (keys from the issuer), the issuer, the audience, that it was made by the
   client of the key login (`azp`), that `auth_time` is no older than `..._KEY_MAX_AGE_SECONDS`, and that the email is the
   same as in your token and verified. A token that is too old or from another client is 401 again; one of another
   person is 403.
4. ACEX finds the address of the device (the primary SSH management connection of the node) and the agent of its site
   (`ssh_session_agent`). The address must be a private IP address.
5. ACEX logs in to Vault with the key token, as you, and asks it to sign your key for a new session id: one principal,
   the address of the device in an extension, valid for a short time. It ends the Vault login again when it has signed.
6. ACEX puts the certificate on the queue `sessions.<agent>` and waits for the agent to say that it is ready.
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

Every session that gets as far as the agent is audited with who, the node, the session and how it went. The key and the
certificate are not.

| Answer | Why |
|---|---|
| 401 with `key_login_required` | there is no key login, or it is too old, or from another client: log in with the security key (the CLI does it) |
| 403 | no permission, a key login of another person or without a verified email, or Vault would not do it for you; the message says which |
| 409 | the node has no SSH connection with a private IP address, or its site names no agent |
| 502 | ACEX cannot get a certificate the agent accepts, or cannot reach the identity provider of the key login: the message says which part |
| 503 | not set up, no agent listening for the site, or the agent is full (`busy`) |
| 504 | the agent did not answer in time |
