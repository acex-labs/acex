# Integrations

ACE-X integrates with several external systems. Each integration has a specific direction and purpose.

## NetBox / IPAM

**Direction:** Read-only (ACE-X queries NetBox; never writes back)

Used as an inventory source and for live data lookups in `compile()` methods.

```python
from acex.plugins.integrations.netbox import Netbox

netbox = Netbox(url="https://netbox.example.com/", token=os.getenv("NETBOX_TOKEN"))
ae.add_integration("ipam", netbox)
```

In a ConfigMap:

```python
class LoopbackIf(ConfigMap):
    def compile(self, context):
        ip = context.integrations.ipam.data.ip_addresses({"device": context.logical_node.hostname})
        lo0 = Loopback(index=0, name="Lo0", ipv4=ip)
        context.configuration.add(lo0)
```

NetBox can also be used as the inventory backend to populate Assets and Logical Nodes automatically (replacing the built-in database backend for inventory).

## HashiCorp Vault

**Direction:** Read-only (ACE-X reads secrets; never writes to Vault)

Used to store SSH credentials and SNMP secrets for network devices. Supports both token auth and AppRole.

```bash
ACEX_CREDENTIALS_VAULT_ADDR=https://vault.example.com
ACEX_CREDENTIALS_VAULT_TOKEN=...
# or AppRole:
ACEX_CREDENTIALS_VAULT_ROLE_ID=...
ACEX_CREDENTIALS_VAULT_SECRET_ID=...
# or, in Kubernetes, the service account of the pod (no secret to store):
ACEX_CREDENTIALS_VAULT_K8S_ROLE=acex
ACEX_CREDENTIALS_VAULT_K8S_MOUNT=kubernetes          # where the Kubernetes auth method is mounted (default)
ACEX_CREDENTIALS_VAULT_K8S_TOKEN_PATH=/var/run/secrets/kubernetes.io/serviceaccount/token   # default
# the certificate check: true (default), false, or the path of the CA file Vault's certificate is checked against:
ACEX_CREDENTIALS_VAULT_VERIFY=true
```

If more than one way to log in is set, the AppRole is used before Kubernetes and Kubernetes before the token. With an
AppRole or Kubernetes the backend logs in again when its Vault token has expired, so a credential with source `vault`
keeps working for as long as the role can log in; the service account token file is read again at every login, since
Kubernetes rotates it. A static token is not renewed: when it expires the credentials read from Vault fail until the
token is replaced and the backend restarted.

A CA file given in `ACEX_CREDENTIALS_VAULT_VERIFY` is used for Vault only. Nothing else the backend calls over HTTPS,
such as the OIDC provider, is affected by it.

If Vault is not configured, credentials are stored encrypted in PostgreSQL using a symmetric key (`ACEX_CREDENTIALS_ENCRYPTION_KEY`).

## Keycloak

**Direction:** ACE-X calls Keycloak to validate tokens; Keycloak never calls ACE-X

All API requests are authenticated via JWT (RS256). At startup ACE-X fetches the JWKS from the Keycloak discovery endpoint and caches it. Agents (collection-agent, telemetry-agent, grafana-sync) also authenticate to the backend using Keycloak client credentials.

```bash
ACEX_ISSUER_URL=http://keycloak:8180/realms/acex
# For agents:
ACEX_CLIENT_ID=collection-agent
ACEX_CLIENT_SECRET=...
```

## InfluxDB

**Direction:** Write-only (device metrics flow into InfluxDB; ACE-X does not read from InfluxDB)

ACE-X generates Telegraf configuration files containing InfluxDB output blocks. Telegraf — managed by the telemetry agent — performs the actual writes. Supports InfluxDB v1, v2, and v3 (Cloud Dedicated / IOx).

```python
ae.observability(
    influxdb=InfluxDBv2(
        url="https://influxdb.example.com",
        org="my-org",
        bucket="network-metrics",
        token=os.getenv("INFLUXDB_TOKEN"),
    )
)
```

## Grafana

**Direction:** ACE-X generates desired state → grafana-sync reads it and reconciles with Grafana's API

ACE-X generates datasource and dashboard JSON from the observability configuration. The grafana-sync agent polls ACE-X every 60 seconds, computes a diff, and applies changes to Grafana via its HTTP API. Dashboards that ACE-X no longer defines are pruned from the managed folder (if `prune_dashboards=True`).

## AI Providers (OpenAI-compatible)

**Direction:** Two-way — ACE-X sends prompts, providers stream completions back

Used by the AI Ops feature. Any OpenAI-compatible endpoint is supported (Groq, OpenRouter, Ollama, local models), over Chat Completions or OpenAI's Responses API, including Azure OpenAI signed in with Entra ID. Configure named providers and per-task failover chains:

```bash
ACEX_AI_OPS_PROVIDERS__GROQ__BASE_URL=https://api.groq.com/openai/v1
ACEX_AI_OPS_PROVIDERS__GROQ__API_KEY=gsk_...
ACEX_AI_OPS_PROVIDERS__LOCAL__BASE_URL=http://localhost:11434/v1
ACEX_AI_OPS_PROVIDERS__LOCAL__API_KEY=ollama
ACEX_AI_OPS_PROVIDERS__LOCAL__MODELS=qwen3:32b
ACEX_AI_OPS_CHAINS__DEFAULT="groq/llama-3.3-70b-versatile, local/qwen3:32b"
ACEX_AI_OPS_CHAINS__ANALYSIS="groq/deepseek-r1"
```

See [AI Ops](../examples/ai_ops.md) for full configuration details.

## Bug reporting (ADO / Slack / folder / webhook)

**Direction:** One-way outbound (ACE-X posts to ADO, Slack or a webhook, or writes a file)

When a user submits a bug report or a feature request via the web UI, ACE-X can create an Azure DevOps work item, post a Slack message, send the report to a webhook and write it to a folder. Each target is off until it is configured, and a report goes to every target that is.

```bash
# Azure DevOps (all four are needed)
ACEX_BUG_REPORT_ADO_SERVICE_PAT=...
ACEX_BUG_REPORT_ADO_ORG=my-org
ACEX_BUG_REPORT_ADO_PROJECT=my-project
ACEX_BUG_REPORT_ADO_FEATURE_ID=123
# Optional: the area the work items are placed in. Without it they land in the root of the project
ACEX_BUG_REPORT_ADO_AREA_PATH='my-project\my-team'

# Slack
ACEX_BUG_REPORT_SLACK_WEBHOOK_URL=https://hooks.slack.com/...

# A folder: each report as a JSON file, its screenshots next to it
ACEX_BUG_REPORT_FILE_DIR=/var/lib/acex/bug-reports

# A webhook: each report as JSON in a POST. The address may carry a credential, so it is kept secret
ACEX_BUG_REPORT_WEBHOOK_URL=https://receiver.example/hooks/acex
# Optional: sent as `Authorization: Bearer <token>`
ACEX_BUG_REPORT_WEBHOOK_TOKEN=...
```

The webhook is for any system that can take a POST: a planning tool, a ticket system, a small function of your own. ACE-X sends it the report and nothing more; what card or ticket it becomes is the receiver's to decide. The body is JSON:

```json
{
  "reporter_id": "…",
  "reporter_email": "…",
  "session_id": "…",
  "type": "bug",
  "title": "…",
  "description": "…",
  "severity": "medium",
  "steps": null,
  "page_url": "https://…",
  "screenshots": ["data:image/png;base64,…"]
}
```

`type` is `bug` or `feature_request`; `severity` is `low`, `medium`, `high` or `critical` for both. `reporter_id` and `reporter_email` are left out when `ACEX_BUG_REPORT_INCLUDE_REPORTER` is `false`. `session_id` is `null` when the web interface did not send one. The screenshots are the images the form sent, up to three, as data URLs. Any 2xx answer means the report was taken; anything else, a redirect included, is a refusal, which the backend log records with the status and without the address or the token. Slack cannot show screenshots: the answer to the web interface says in `screenshots_kept` whether a target that keeps them took the report.

A report is accepted (202) when at least one target took it, and the answer names them in `dispatched_to`. A report that no target took is not saved anywhere, so it is refused and the web UI says that it was not sent: 502 when every configured target failed, 503 when none is configured. Why a target failed is in the backend log.

A report shows who sent it, by id and email, and the session it was sent from when the web interface sends one (the header `X-ACEX-Session`; see [the audit log](api-faq.md)). The session id is random, one for each browser tab, and with the audit log recording calls it leads to what the person did and ran before the problem. To keep a report from naming the reporter, set `ACEX_BUG_REPORT_INCLUDE_REPORTER=false`: the report then carries the session id and neither the id nor the email. The default is `true`.

The names carry the `ACEX_` prefix, like every other setting. A variable without it, such as `BUG_REPORT_FILE_DIR`, is not read.
