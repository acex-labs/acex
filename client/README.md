# ACE-X Client

Synchronous Python client for the ACE-X backend.

## Installation

```bash
pip install acex-client
```

## Quick start

```python
from acex_client import Acex

with Acex(base_url="https://acex.local") as client:
    result = client.inventory.sites.query(name="stockholm")
    for site in result:
        print(site.id, site.name)
```

Auth is auto-detected from `/auth/config`. Override via env vars:

- `ACEX_BASE_URL` — backend URL
- `ACEX_ISSUER_URL`, `ACEX_CLIENT_ID`, `ACEX_CLIENT_SECRET` — OIDC override
- `ACEX_CLIENT_KEY_FILE` (and `ACEX_CLIENT_CERT_FILE`, `ACEX_CLIENT_KEY_ID`, `ACEX_CLIENT_ASSERTION_AUDIENCE`) — log in with a private key instead of a secret, see below
- `ACEX_VERIFY_SSL=false` — disable TLS verification

Every call carries the header `X-ACEX-Session`, so that the API's audit log and a bug report can tell what one session did.
`Acex()` makes a random id for each instance; give your own with `Acex(base_url=..., session_id="nightly-sync")`.

or inject an `AuthProvider` directly:

```python
from acex_client.auth import ClientCredentialsAuth

auth = ClientCredentialsAuth(client_id="...", client_secret="...", issuer_url="...", verify_ssl=True)
with Acex(base_url="...", auth=auth) as client:
    ...
```

### A private key instead of a secret

A service account can prove itself with a key, so that no secret has to be stored. Set `ACEX_CLIENT_KEY_FILE` to a PEM
private key (RSA, or EC on P-256, P-384 or P-521) in place of `ACEX_CLIENT_SECRET`; setting both is an error. The client
signs a short assertion (`private_key_jwt`, RFC 7523) each time it asks for a token, and the identity provider checks it
against the certificate it holds for the client. The file is read again for every token request, so a key that is
replaced on disk is used from then on. It needs the `cryptography` package: `pip install "acex-client[certificate]"`.

```bash
ACEX_CLIENT_ID=session-proxy
ACEX_CLIENT_KEY_FILE=/etc/acex/client.key
```

- In Keycloak, set the client's *Client authenticator* to *Signed JWT*, and under *Keys* import the certificate with
  *Use JWKS URL* off. Leave `ACEX_CLIENT_KEY_ID` out: with a `kid` Keycloak looks for a key of that name and refuses
  the login with `Unable to load public key`.
- `ACEX_CLIENT_CERT_FILE` (the PEM certificate for the key) adds its thumbprint to the assertion, for an identity
  provider that finds the key that way. Keycloak ignores it. It is checked against the key, so a certificate for
  another key stops the client at start.
- `ACEX_CLIENT_ASSERTION_AUDIENCE` is who the signed assertion is for (its `aud`). By default it is the identity
  provider's token endpoint, which is what RFC 7523 and Entra ID ask for. Keycloak 26.2 and 26.8 accept the token endpoint
  and the issuer URL, and refuse any other value with `Invalid token audience`. Set the variable to the issuer URL for an
  identity provider that wants that instead.
- The values are paths to files. Text pasted into `ACEX_CLIENT_KEY_FILE` or `ACEX_CLIENT_CERT_FILE` is refused with a
  message that says so, and the message never repeats the key.
- A service that installs `acex-client` without the `certificate` extra stops with a message that names it. The
  collection agent, the telemetry agent and grafana-sync are built that way today and log in with a secret.
- The client sends no `scope`, as with a secret.

## Namespaces

| Namespace | Resources / actions |
|---|---|
| `client.inventory` | `sites`, `regions`, `availability_zones`, `contacts`, `contact_assignments`, `assets`, `asset_clusters`, `collection_agents`, `credentials`, `logical_nodes`, `management_connections`, `node_instances`, `node_credentials(node_id)`, `site_credentials(site_name)` |
| `client.observability` | `agents` (with bound `outputs`, `rules`, `nodes`), `grafana`, `metrics` (`.list()`, `.label_values()`, `.query()`) |
| `client.operations` | `config_history.list_changes()`, `lldp` (`.upload()`, `.topology()`, `.by_site()`, `.get()`, `.reverse()`) |
| `client.oper` | `kinds()`, `list()`, `get()`, `upload()`: the latest snapshot of what the drivers read, per node and kind |
| `client.config_components` | `catalog()`, `generate()`, `reconcile()`, `drivers()`, `translate()` |
| `client.neds` | `list()`, `get()`, `download()` |
| `client.ai` | `ask()`, `analyze()` (SSE-streamed) — `None` if backend has no `ai_ops` mounted |
| `client.compliance` | `overview()`, `node()`, `site()`, `region()` |
| `client.policies` | `software` (`.query()`, `.get()`, `.create()`, `.update()`, `.delete()`) |
| `client.system` | `auth_config()` |

## CRUD pattern

Each resource inherits the mixins for the verbs it supports. All mutations
return a `LiveInstance` proxy that holds the Pydantic model; `.save()` diffs
against the original and PATCHes only changed fields, `.delete()` removes
the resource:

```python
site = client.inventory.sites.create(name="stockholm", city="SE")
site.display_name = "Stockholm HQ"
site.save()  # PATCH /inventory/sites/{id} with {display_name: ...}
site.delete()  # DELETE /inventory/sites/{id}
```

`get`, `update`, `create`, `delete` all raise `AcexNotFoundError` on HTTP 404
rather than returning `None` — wrap in `try/except` for "if exists" flows.

## Actions and sub-resources

Action methods use `@action(method, path_template)`:

```python
client.inventory.collection_agents.manifest(id=1)
client.inventory.collection_agents.ack(id=1, payload=CollectionAgentAck(config_revision=5))
```

CVE payload models format their date fields as ISO 8601 strings when dumped,
so they work with the standard client actions without custom request handling.

Bound sub-resources are accessed via `.parent_or_id`:

```python
client.inventory.collection_agents.rules(1).create(region="eu")
```

Via a `LiveInstance`, the bound sub-resource is exposed as an attribute:

```python
agent = client.observability.agents.get(1)
agent.rules.create(region="eu")
```

## Errors

```python
from acex_client import (
    AcexNotFoundError,
    AcexValidationError,
    AcexAuthError,
    AcexPermissionError,
    AcexServerError,
    AcexTimeoutError,
    AcexConnectionError,
)
```

All errors inherit from `AcexError`. HTTP errors carry `status_code` and
`body` attributes.

## Examples

See `examples/crud.py` and `examples/observe.py`.
