# ACE-X Worker

Runs ACE-X jobs. A worker talks to the backend only through the acex API
(acex-client); it does not import backend code.

## Development

```bash
cd worker
poetry install
poetry run pytest
```

## Running

```bash
ACEX_BASE_URL=http://localhost:8080 \
ACEX_CLIENT_ID=acex-worker \
ACEX_CLIENT_SECRET=... \
poetry run acex-worker
```

At startup the worker logs in to the API with its service account (OIDC
client credentials) and asks `POST /workers/connect` for the broker and the
queues that carry the job types it has code for.

## Configuration

| Env var | |
|---|---|
| `ACEX_BASE_URL` | The acex backend. Default `http://127.0.0.1:8080/`, the backend's dev port. |
| `ACEX_CLIENT_ID` | The worker's OIDC client. Defaults to the backend's client from `/auth/config`. |
| `ACEX_CLIENT_SECRET` | Required when the backend has auth enabled, unless a key file is given. |
| `ACEX_CLIENT_KEY_FILE` | A PEM private key in place of the secret, for an identity provider that holds the client's certificate. See the client's README for the related `ACEX_CLIENT_CERT_FILE`, `ACEX_CLIENT_KEY_ID` and `ACEX_CLIENT_ASSERTION_AUDIENCE`. |
| `ACEX_ISSUER_URL` | Overrides the issuer from `/auth/config`. |
| `ACEX_VERIFY_SSL` | `false` turns off TLS verification. |
| `ACEX_BROKER_TLS_CA_FILE` | CA bundle that the broker's certificate is checked against, when the API says to use TLS. Default: the system's trusted roots. |
| `ACEX_BROKER_TLS_CERT_FILE`, `ACEX_BROKER_TLS_KEY_FILE` | Client certificate and key to present to the broker, for a broker or gateway that requires one. Set both or neither. They are read at every reconnect, so a renewed certificate is used without a restart. |

## AI agents

A step of an AI agent's run (`acex.ai.agent_step`, queue `acex.ai`) is one model round and the tool calls it made.
The worker asks the backend for the step (`GET /api/v1/workers/ai_runs/{id}/steps/{n}`), gets the model's round
through the backend (`POST .../round`: provider keys stay in the backend) and calls ACE-X's tools through the MCP
server with the agent's own token, which the backend hands out for the step. What the step adds is written to the
run's transcript (`POST .../events`) as it happens. The worker's service account needs `ai.agents.report`, and the
worker must reach the MCP server at the backend's `ACEX_AI_OPS_MCP_SERVER_URL`.

## CVE sync

A sync job (`acex.cve.sync`) brings the CVEs of CPE products, e.g. `cpe:2.3:o:cisco:ios_xe`, up to date with NVD.
Without `targets` it asks the backend (`GET /api/v1/cves/targets`) for the OS products the inventory's nodes run. A
product never synced is fetched whole; after that, only what NVD changed since its last sync. Each product is
reported synced (`PUT /api/v1/cves/targets/synced`) when it is done, so a job that stops halfway starts over on that
product only. The backend works out which CVEs affect which assets.

## NVD API key

The worker fetches the optional NVD key from the backend once per sync job.
Without a key, it uses NVD's lower request rate. The worker does not read
`NVD_API_KEY` from its environment.

Manage the key with an authenticated `acex-client`:

```python
from acex_devkit.models.cve import CveApiKeyUpdate

client.cves.api_key.update(payload=CveApiKeyUpdate(api_key=nvd_api_key))  # Save or replace
key = client.cves.api_key.get()  # None if not configured
client.cves.api_key.delete()  # Remove
```

The same operations are available through `PUT`, `GET`, and `DELETE` at
`/api/v1/cves/api_key`. For `PUT`, send `{"api_key": "<nvd-api-key>"}`.

The backend stores the key encrypted using `ACEX_CREDENTIALS_ENCRYPTION_KEY`.
Keep that encryption key stable across restarts and replicas. Any authenticated
caller can manage or retrieve the NVD key. Use HTTPS outside local development;
dev mode disables authentication.
