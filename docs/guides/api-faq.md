# API access: questions and answers

How to call the ACEX API from a script or another system, and how to read the inventory. The examples use two
placeholders: `ISSUER` is the OIDC realm of your installation and `API` is the address of the API.

```bash
ISSUER=https://keycloak.example.com/realms/acex
API=https://acex.example.com
```

## Authentication

### How do I authenticate?

Send an access token from your identity provider in the `Authorization` header:

```bash
curl -s "$API/api/v1/inventory/node_instances" -H "Authorization: Bearer $TOKEN"
```

The API accepts a JWT signed with RS256, issued by the configured issuer (`ACEX_OIDC_ISSUER_URL`), with the audience
`acex` (`ACEX_OIDC_AUDIENCE`). The OpenAPI document and the Swagger page need no token.

### How do I get a token for a script or another system?

Give the system its own client in the realm, so that it can be disabled without touching anyone else. In Keycloak:

1. Create a client with **Client authentication** on and **Service accounts roles** on.
2. Add an **Audience** mapper to it that adds the client `acex` to the access token. Without it the API answers
   `Invalid audience`.
3. Copy the client secret from the **Credentials** tab and keep it in your secret store.

Then ask for a token with the client credentials grant:

```bash
curl -s -X POST "$ISSUER/protocol/openid-connect/token" \
  -d grant_type=client_credentials -d client_id=<CLIENT_ID> -d client_secret=<CLIENT_SECRET>
```

The answer holds `access_token` and `expires_in`, the lifetime in seconds. There is no refresh token: ask again when
the token has expired.

### How do I get a token with my own account?

Use the device authorization grant. It works for any user of the realm, and needs no secret. Turn it on once for the
client you log in with (Keycloak: the client, Settings, **OAuth 2.0 Device Authorization Grant**). Then:

```bash
curl -s -X POST "$ISSUER/protocol/openid-connect/auth/device" -d client_id=acex
```

The answer holds `user_code`, `verification_uri` and `device_code`. Open the address in a browser, log in and enter the
code. Then fetch the token. While you have not finished the login the answer is `authorization_pending`, so ask again
every `interval` seconds:

```bash
curl -s -X POST "$ISSUER/protocol/openid-connect/token" \
  -d grant_type=urn:ietf:params:oauth:grant-type:device_code -d client_id=acex -d device_code=<DEVICE_CODE>
```

The answer holds an `access_token` and a `refresh_token`. Get a new access token with:

```bash
curl -s -X POST "$ISSUER/protocol/openid-connect/token" \
  -d grant_type=refresh_token -d client_id=acex -d refresh_token=<REFRESH_TOKEN>
```

The session ends when it has been idle for too long or has reached its maximum age, and then you log in again. Both are
set in the realm. A login by a person is for trying things out. A system that runs by itself should have a client.

### Why does `username` and `password` in curl not work?

The password grant is off for the client of the web interface, and the answer is `Client not allowed for direct access
grants`. Use the device authorization grant above.

### Why do I get 401?

The `detail` in the answer says why:

| `detail` | Cause | Do this |
|---|---|---|
| `Not authenticated` | There is no `Authorization: Bearer ...` header, or it is malformed | Send the header |
| `Token has expired` | The token is too old. A copied token usually is | Ask for a new one |
| `Invalid audience — expected 'acex'` | The token has no audience `acex` | Add an Audience mapper to the client |
| `Invalid issuer — expected '...'` | The token comes from another realm or another address of the realm than the one the API trusts | Ask the issuer address the API names |
| `Invalid token signature` | The token is not from the issuer, or is cut off | Check that the whole token was copied |

A 503 with `Identity provider unavailable` means the API cannot reach the issuer to check the signature. Try again.

### How long does a token last, and how is it renewed and revoked?

The identity provider decides the lifetime: read `expires_in` in the answer (the realm that comes with the Docker Compose
setup uses one hour). The API checks the signature and the claims itself and does not ask the provider whether a token
has been revoked. Disabling a client or a user, or changing a secret, therefore stops new tokens at once but a token
that is already issued works until it expires.

### Which permissions are needed? Can I have a read-only account?

Every route needs a **permission**, in pairs that read and write an area (`nodes.read`, `nodes.write`), and on their
own where an area has more to allow (`credentials.reveal`, `operations.apply`). The backend names the permissions and
says which route needs which. It names no roles and applies no rules of its own: which people, services and AI clients
get a permission is decided where the roles are made, in your identity provider (see below).

Yes, a read-only account is one role: `*.read` holds every permission that reads, and none that writes, reveals a login
or runs anything on a device.

What only machines do has verbs of its own, so that no pattern a person's role holds covers it: `.report` to send in
what a machine observed or the state of its work (`oper.report`, `configurations.report`, `collection.report`,
`observability.report`, `workers.report`), whichever machine collects it, `.connect` to get a login to the
infrastructure (`workers.connect`), and `.serve` to serve SSH sessions as the session proxy, which is handed the login of
a device (`operations.session.serve`). `*.read` and `*.write` never cover them; `*.report` covers every `.report`.
A beginning as `operations.*` covers nothing that ends in `.serve`, so a person's role for Operations does not hand
out the login of a device: only `operations.session.serve` by name, `*.serve` and `*` do.
`GET /auth/permissions` marks them `machine`.

A few routes take any valid token, because they only describe the installation or the caller: `GET /health`,
`GET /health/about`, `GET /changelog`, `GET /auth/permissions`, `GET /auth/me` (what your own token holds),
`GET /audit/trail` (whether to send the click trail) and `GET /audit/usage/access` (whether to show usage).
`GET /auth/config`, `GET /services`, the zero-touch routes a device calls and the webhook of a git repository take none.

Until a mode is `enforce` (see [How do I roll it out?](#how-do-i-roll-it-out)), a token that holds no permission can
still read and write the inventory, so treat every such token as full access to it:

- give each integration its own client, so that it can be disabled by itself,
- keep the client secret in a secret store and not in a script,
- keep the lifetime of the token short.

### Which permissions are there?

<!-- permissions:start -->
| Permission | Allows to |
|---|---|
| `nodes.read` | read the nodes, their assets, clusters and management connections, and their configurations |
| `nodes.write` | create, change and delete nodes, assets, clusters and management connections |
| `sites.read` | read the sites, regions and availability zones |
| `sites.write` | create, change and delete regions, availability zones and sites, and decide where a site is |
| `contacts.read` | read the contacts and what they are assigned to |
| `contacts.write` | create, change, assign and delete contacts |
| `topology.read` | read the topology and where its nodes are drawn |
| `topology.write` | move and reset where the nodes of the topology are drawn |
| `platforms.read` | read the hardware platforms and which models are enabled |
| `platforms.write` | enable and disable hardware models |
| `policies.read` | read the software policies |
| `policies.write` | create, change and delete software policies |
| `compliance.read` | read how compliant the nodes are with their configuration and software |
| `drivers.read` | list the installed drivers and download their packages |
| `configurations.read` | read the configuration components and compute configuration from them, which changes nothing |
| `configurations.report` | send the configuration a collector read from a node |
| `credentials.read` | read the stored logins without their secrets, and which nodes and sites use them |
| `credentials.write` | create, change and delete stored logins, and give them to nodes and sites |
| `credentials.reveal` | read the stored login of a device in the clear |
| `operations.read` | list the actions, the kinds of jobs, the changes of configuration and the tree of a patch |
| `operations.execute` | run raw commands on devices |
| `operations.apply` | send a patch of configuration to devices |
| `operations.session` | open an SSH session to a device through the agent of its site, with a certificate made for that session |
| `operations.session.serve` | serve SSH sessions as the session proxy: take a session once, use the login of its node without showing it to anyone, write what is typed and close it |
| `operations.session.review` | read which SSH sessions went through the session proxy and the lines that were typed in them |
| `operations.inspect` | plan a patch and run the actions, which read from devices and change nothing |
| `operations.runs.read` | list and read runs and their reports, which hold what the devices answered |
| `operations.jobs` | list, read, queue again, cancel, delete and purge the jobs you started |
| `operations.jobs.all` | list, read, queue again, cancel, delete and purge the jobs other people started |
| `workflows.read` | list and read workflow definitions, and check a graph |
| `workflows.write` | create, change and delete workflow definitions, which are stored commands |
| `workflows.run` | start, continue, stop and delete workflow runs |
| `workflows.runs.read` | read a workflow run and the artifacts its steps leave |
| `workflows.runs.browse` | list workflow runs and read what the nodes answered in a step |
| `workers.connect` | receive the login to the message broker |
| `workers.report` | report the state and the result of a job |
| `audit.read` | read the audit log: who did what, and when |
| `audit.sessions.read` | read what one session did, given its id, without who it was |
| `audit.trail.write` | send the click trail of the web interface for one's own session |
| `vulnerabilities.read` | read the vulnerabilities, what they apply to and what was decided about them |
| `vulnerabilities.write` | sync and triage vulnerabilities, choose what they are looked up for, and set the key of the lookup |
| `vulnerabilities.accept_risk` | grant a vulnerability an exception: no action needed until a date |
| `observability.read` | read the telemetry agents, the outputs and the Grafana dashboards and data sources |
| `observability.write` | create, change and delete telemetry agents, their nodes and their rules |
| `observability.report` | acknowledge, as a telemetry agent, the configuration it runs |
| `observability.metrics.read` | read metrics, the time series that telemetry collects |
| `observability.secrets.reveal` | read what telemetry logs in with in the clear: SNMP communities and passwords, and the login to InfluxDB |
| `oper.read` | read the operational state that drivers last collected from the nodes |
| `oper.report` | send the operational state a collector read from a node |
| `collection.read` | read the collection agents and what each of them collects |
| `collection.write` | create, change and delete collection agents, their nodes and their rules |
| `collection.report` | acknowledge and send, as a collection agent, what it collected |
| `git.read` | read the git repositories, their files and their open merge requests |
| `git.write` | add, change, sync and remove git repositories, and send merge requests |
| `ztp.read` | read the zero-touch settings, the discovered devices, the calls and the DHCP configuration |
| `ztp.write` | change the zero-touch settings, approve or reject discovered devices, and enroll, provision, reset or cancel them |
| `ai.read` | list the AI providers and their models |
| `ai.use` | ask the AI assistant, and have it analyse a configuration |
| `ai.settings.write` | write the organization context: what every AI is told about the organization |
| `ai.agents.read` | read the AI agents (their persona, models, limits and identity) and the skills |
| `ai.agents.write` | create, change and delete AI agents and skills, assign skills, set the secret of an agent's client and check its identity |
| `ai.agents.runs.read` | read the runs of AI agents and their transcripts, which hold what the agents read |
| `ai.agents.run` | run an AI agent on a task now, and cancel its runs |
| `ai.agents.report` | run the steps of AI agents' runs, as a worker: get an agent's token, ask for model rounds and write the transcript |
| `notifications.read` | read the notification destinations and the messages sent to them |
| `notifications.write` | create, change, test and delete notification destinations, and set where they post and how they sign |
| `notifications.report` | send notifications, as a worker: get where a message goes and what it says |
| `bug_reports.write` | send a bug report or a feature request |
<!-- permissions:end -->

A guarded route asks for one of them, and its description in the API reference names it. A token holds a permission when
it lists it among its roles. A role with any other name counts for nothing in the API, also one called `admin`.
`GET /api/v1/auth/permissions` lists the permissions and how the checks of this installation are set.
`GET /api/v1/auth/me` shows what your own token holds: its roles, also those that give nothing, and each permission
with its grants, the roles that give it and where (`scope`, null for everywhere). A role made of permissions in
Keycloak reaches the token as the permissions themselves, so they are listed as given by their own names.

`operations.jobs` lets a person list, read, queue again, cancel and delete the jobs they started. To do the same with
the jobs other people started, they also need `operations.jobs.all`. Without it, the job list holds only their own jobs,
another person's job answers 404 as if there were none, and a purge deletes only their own. A person started a job when
its `created_by` is their user name, or their `sub` for jobs recorded that way. It follows the mode of the other checks:
nothing changes while `ACEX_AUTHZ_OPERATIONS_MODE` is `off`, `log` writes a line for each caller that would see less, and
`enforce` limits them. A role that holds `operations.*` or `*` already holds it. A role that lists `operations.jobs` by
name does not, so add `operations.jobs.all` to the roles whose people should keep seeing everyone's jobs before you
enforce. The runs under Operations and Workflows have permissions of their own, which this does not change.

The runs of AI agents are shared, as the agents are: `ai.agents.runs.read` reads every run, whoever started it. A run's
transcript holds what the agent read with its own roles, so whoever holds `ai.agents.runs.read` sees what the agent was
allowed to read, which can be more than their own roles allow. Give it with the agents' roles in mind. Workers run the
steps of a run with `ai.agents.report`, which hands out the agent's token; `*.report` covers it.

`audit.read` lets a person read the audit log under Activity, which records who started, queued again, cancelled and
deleted jobs, and who decided what about a vulnerability. `vulnerabilities.accept_risk` lets a person grant a
vulnerability an exception, no action needed until a date; anyone may assess one for remediation or as not
applicable. Both follow `ACEX_AUTHZ_MODE`.

The audit log can also record the calls made to the API. Nothing is recorded until you ask for it, and each part is a
setting of its own:

| Setting | What it does |
|---|---|
| `ACEX_AUDIT_CHANGES` | Record every call that changes or runs something (`POST`, `PUT`, `PATCH`, `DELETE`), a refused one too, and every read of a stored device login. Off by default. |
| `ACEX_AUDIT_READS` | Record every read (`GET`). The web interface reads by itself to stay up to date, so reads that are the same (the same person, session, route, ids and status) are joined into one row with how many they were and when the first and the last came. Off by default. |
| `ACEX_AUDIT_COLLAPSE_SECONDS` | How long a joined row stays open, counted from its first read (300). With 0 there is a row for every read. Rows still open when the API stops are written then. |
| `ACEX_AUDIT_CLICKS` | Have the web interface send its click trail: the pages that are opened, the buttons and links that are clicked, with their label, and the errors of the page. What someone types is not sent. Off by default. |
| `ACEX_AUDIT_DATABASE_ENABLED` | Keep what is recorded in the ACEX database, in the table of the audit log. Calls and steps older than `ACEX_AUDIT_DATABASE_RETENTION_DAYS` (90) are removed; the entries of actions stay. |
| `ACEX_AUDIT_LOG_ENABLED` | Write each call as one JSON line to the log `acex.audit.requests`. |
| `ACEX_AUDIT_USER_ID` | `pseudonym` (the default: the same person always gets the same id, made with `ACEX_AUDIT_PSEUDONYM_KEY`), `name` or `none`. |
| `ACEX_AUDIT_EXCLUDE_CLIENTS` | Clients, comma-separated by the `azp` of their token, whose calls are not recorded, such as the agents and the workers. |

A call is recorded with the time, the person, the method, the route as it is declared (`/api/v1/nodes/{id}`), the ids that
were in the path, the status and the session id from the header `X-ACEX-Session`. The body, the query, the headers and
the token are never recorded. A call that has no caller, such as one to a path that is open or one with a token that was
refused, is not recorded. The API does not start when recording is on without a place to keep the calls, or with
`pseudonym` and no key. Code can add a place of its own with `engine.add_audit_target(target)`, where `target` has a
`write(records)` method.

The click trail is for following what someone did before a problem. The web interface asks `GET /api/v1/audit/trail`
whether to send it and, where it should, sends a small batch every few seconds with `POST /api/v1/audit/trail`, under the
session id of the tab. A label is the text of the button or link, so it can hold the name of what was clicked, such as a
node or a site. Text that matches what is in a field of the page and email addresses are replaced before it is sent, and
the query of an address is never sent. The trail is the browser's own account of what happened: someone who is logged in
can send steps of their own under their own name, so it is not evidence of what was done. The calls to the API are.

The recorded calls and the trail are read with `GET /api/v1/audit` and `audit.read`. Without `kind` the list holds the
entries of actions only, so that what was recorded does not bury them. `method` or `status` makes it the calls, `route`
or `session_id` the calls and the trail, and `kind=calls`, `kind=trail` or `kind=all` asks outright. `actor` is the
person's id as it was recorded, `since` and `until` bound the time and `route` matches from the start. To follow what led
up to a problem someone reports with a session id, `GET /api/v1/audit/sessions/{session_id}` lists the calls and the
trail of that session, the first first, and does not say who it was. It needs `audit.sessions.read`, which lets a person
do only that, so a support role can have it without `audit.read`. Both follow `ACEX_AUTHZ_MODE`.

With the database target on, **Activity › Usage** shows how much ACEX is used, to whoever has `audit.read`:
`GET /api/v1/audit/usage` counts the active users per day and per week and lists the most visited pages and the most
used functions of a period, 30 days unless `since` and `until` say otherwise. Days and weeks are in UTC. It counts page
views and the calls that change or run something and succeeded, never reads, since the web interface reads by itself,
and it names nobody. Pages need `ACEX_AUDIT_CLICKS` and functions `ACEX_AUDIT_CHANGES`; with `ACEX_AUDIT_USER_ID=none`
there are no numbers of users. The agents and workers change things too, so list their clients in
`ACEX_AUDIT_EXCLUDE_CLIENTS`, or they are counted as users.

What the parts of ACEX call, and so what their accounts need once the checks are on:

| Part | Needs |
|---|---|
| The collection agent | `collection.read` and `collection.report` for its manifest and its results, `credentials.reveal` to log in, `drivers.read` to install its drivers, `configurations.report` to send the configuration it reads, and `oper.report` to send the facts and the LLDP neighbors it reads |
| The worker | `workers.connect` and `workers.report`, `credentials.reveal` to log in, `drivers.read`, `nodes.read` for the nodes it works on, `configurations.report`, `workflows.runs.read` for the run of a step, `ztp.read` for the zero-touch settings, and `vulnerabilities.read` and `vulnerabilities.write` to sync the CVEs |
| The web interface | what the person does in it: the `.read` permissions of what they look at (`*.read` for everything), the `.write` of what they change, `credentials.reveal` when they reveal a login, the permissions that begin with `operations.` and `workflows.` for what they order under Operations, `vulnerabilities.accept_risk` to grant a vulnerability an exception, `ai.use` for the assistant, `audit.trail.write` where the click trail is on, and `bug_reports.write` to report a bug |
| The session proxy | `operations.session.serve` to take a session, use the login of its node, write the lines typed and close it. The permission is checked in every mode of the authorization, also where it is `off`, because the route hands out a login. Nothing else |
| The telemetry agent | `observability.read`, `observability.report` to acknowledge its config, and `observability.secrets.reveal` to fetch its `telegraf.conf` with the logins in it |
| The Grafana sync | `observability.read`, and `observability.secrets.reveal` to give Grafana its login to InfluxDB |

A person does not need `workers.connect` and `workers.report`, and a
worker needs nothing that orders commands.

### How do I make the roles?

A role is yours to make and to name: an administrator with every permission, a network engineer who may plan and read
but not send, a role for the workers. Make it where your users and clients are, in the identity provider.

In Keycloak, the permissions are client roles of the client `acex`, and a role of the realm made of some of them, a
composite role, gives a token those permissions:

1. Create the client roles: `python -m acex.permissions keycloak > roles.json`, then **Realm settings**, **Action**,
   **Partial import**.
2. Create a realm role, for example `network-operator`, then **Associated roles**, **Assign role**, filter by clients
   and pick the permissions of `acex` that it holds, or the patterns among them (`*.read`, `*.write`, `*.report`,
   `*`), each of which is one role however many permissions it covers.
3. Give the role to a group, a user or the service account of a client. Keycloak then lists the permissions of the role
   in the access token, at `resource_access.acex.roles`, which the API reads. A client without full scope (**Full scope
   allowed** off) gets them when it has a scope mapping for the role.

The realm of the Docker Compose setup has four roles made this way, as an example: `acex-admin` for the user `admin`,
with `*.read`, `*.write` and what people do beyond them, and nothing only machines do; `acex-viewer` for the user
`viewer`, with `*.read`; and `acex-service` for the client of the agents and the worker, with `*.report`,
`workers.connect` and what the table above lists for them. A fourth, `acex-session-proxy`, holds only
`operations.session.serve`, for the client of the session proxy. A Keycloak volume from before them does not have them,
since Keycloak imports a realm only once.

A role in the token that is a pattern holds what it covers: a beginning as `operations.*` (not what ends in `.serve`), an
ending as `*.read`, or `*` for everything, also what only machines do. A pattern is one role in the token however many permissions it covers,
which keeps tokens small.

Where in the token the roles are read from is `ACEX_AUTHZ_ROLES_CLAIMS`: by default `realm_access.roles` and
`resource_access.<audience>.roles`, which is where Keycloak puts the realm roles and the roles of the client `acex`.
Another identity provider takes other dotted paths, comma-separated (for example `roles` or `groups`). A claim that is
one string of names with spaces between them, such as `scope`, is read as well.

### My identity provider cannot make a role of permissions. What then?

Then the settings can say what a role holds. `ACEX_AUTHZ_BUNDLES` names roles and the permissions of each, as JSON or as
one variable for each role:

```
ACEX_AUTHZ_BUNDLES='{"network-operator": ["operations.inspect", "operations.runs.read", "workflows.run"]}'
ACEX_AUTHZ_BUNDLES__READER=operations.inspect,operations.runs.read
```

The name of a role in the second form is the end of the variable in lower case, so a name with a hyphen needs the JSON
form. A permission or a pattern that does not exist stops the API at startup with a message that names it. Nothing has
to be listed here for a role that the identity provider makes of permissions.

### I have `ACEX_AUTHZ_MODE` on and run telemetry. What do I do before I upgrade?

Give the accounts of the telemetry agent and of the Grafana sync the permission `observability.secrets.reveal`. Until now
any valid token could fetch a telemetry agent's config with its logins (`reveal_secrets=true`) and the Grafana
datasource with the login to InfluxDB. With `enforce`, an account without the permission is refused: the telemetry agent
gets no new config, and the Grafana sync stops syncing datasources and dashboards. Create the client role `observability.secrets.reveal` on the client `acex` and add it to the role of those accounts.

### I had `ACEX_AUTHZ_MODE` on with the roles `acex-admin` and `acex-service`. What do I do before I upgrade?

From 7.5 the backend knew those two roles by name and let both read a device login. It knows no role by name now, so a
token that only lists `acex-admin` or `acex-service` is refused where `ACEX_AUTHZ_MODE` is `enforce`. Do one of these
first. Both leave the version you run now as it is, so there is no moment when nobody gets in:

- **In Keycloak.** Create the client role `credentials.reveal` on the client `acex` (**Clients**, `acex`, **Roles**,
  **Create role**). Add it to both roles (**Realm roles**, the role, **Associated roles**, **Assign role**, filter by
  clients). A new access token of an agent then lists `credentials.reveal` at `resource_access.acex.roles`, next to the
  role at `realm_access.roles`.
- **Or in the settings.**
  `ACEX_AUTHZ_BUNDLES='{"acex-admin": ["credentials.reveal"], "acex-service": ["credentials.reveal"]}'`

Then upgrade. `ACEX_AUTHZ_ADMIN_ROLE` and `ACEX_AUTHZ_SERVICE_ROLE` are no longer read: if one of them gave a role
another name, use that name above, and remove both when you upgrade. The API does not start with one of them set while
a check is on, and says so. Afterwards, add the other permissions to the roles as you turn on
`ACEX_AUTHZ_OPERATIONS_MODE`.

### I have `ACEX_AUTHZ_MODE` on. What do I do before I upgrade to a permission on every route?

Until now `ACEX_AUTHZ_MODE` checked reading a login in the clear, the audit log, accepting a risk, metrics, operational
state and the logins of telemetry. Now it checks every route outside operations and workflows, so with `enforce` a token
that does not hold the new permissions is refused where it was let through. Before you upgrade, give the roles what the
table above lists, for example `*.read` and the `.write` permissions people use to the role of people, and the
permissions of the agents and the worker to `acex-service`. Or set `ACEX_AUTHZ_MODE=log` while you upgrade and read the
log, then set it back.

Four permissions are renamed: oper.write is now `oper.report`, configurations.observed.write is now
`configurations.report`, sites.edit is now `sites.write` and workflows.edit is now `workflows.write`. A role that lists
an old name holds nothing by it; import the client roles again and give the roles the new names.

### How do I roll it out?

Two settings decide, and both are `off` until they are changed: `ACEX_AUTHZ_OPERATIONS_MODE` for everything that runs on
or reads from devices through operations, workflows and workers, and `ACEX_AUTHZ_MODE` for all the others. Each can be
switched on in its own time.

| Mode | A token without the permission |
|---|---|
| `off` | is let through, as before |
| `log` | is let through, and the API logs who would have been refused (once for each caller and route every ten minutes) |
| `enforce` | is refused with 403 |

1. Make the roles and give them to the people and to the service accounts of the clients: the collection agent, and the
   worker, which is a client of its own.
2. Check that a token lists what you expect: decode the access token, not the ID token that the web interface reads for
   its own checks.
3. Set the mode to `log`, let people and workers do what they do for a round, and read the log. A `Would be refused` line
   names the caller (the client or the user), the permission it lacks and the roles its token does list.
4. When it stays quiet, set the mode to `enforce`.
5. Start workers only after `ACEX_AUTHZ_OPERATIONS_MODE` is `enforce`: until then any valid token of the installation can
   order commands once a worker is connected.

Reading what there is to order and how a workflow is built needs `operations.read` (`GET /operations/patch/tree`,
`GET /operations/actions`, `GET /workers/job_types`) and `workflows.read` (`POST /operations/workflows/check`, and
listing and reading saved workflows).

### What may AI do, and how is it limited?

What an AI may do is decided where the roles are made, in your identity provider, never in ACEX: an AI acts for a
person, and its token holds at most what that person holds, limited by the scope of the AI's client. Every entry of the
audit log names the client it came through (`client`, the token's `azp`), so you can tell what the assistant or an MCP
client did for someone.

**The assistant in ACEX.** With OIDC on, the assistant never uses the person's own token. It exchanges it (RFC 8693)
for one of its own client and calls ACEX with that:

```bash
ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID=acex-aiops
ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET=...
```

The client is confidential, has standard token exchange on (`standard.token.exchange.enabled`, Keycloak 26.2 or later)
and is in the audience of the web interface's tokens (an audience mapper on the client `acex`). Without these settings,
and with OIDC on, the assistant answers no one (503) and the API warns about it when it starts.

The identity provider exchanges a token only while the person's session behind it is active, though the API accepts
the token until it expires. Keep the session's idle timeout longer than the access token's lifetime (in Keycloak,
**SSO Session Idle** longer than **Access Token Lifespan**), or the assistant stops answering before the token runs
out. When that happens it answers 401, *Your session at the identity provider has ended: log in again.*

**AI clients over MCP** (Claude, Cursor and the like). A person logs in to the MCP server through the public client
`acex-mcp`, with PKCE, and the server passes the token on to ACEX. Set where clients reach the server, so that it tells
a client without a token where to log in (`/.well-known/oauth-protected-resource`):

```bash
ACEX_MCP_PUBLIC_URL=https://mcp.example.com
```

The client needs the client id `acex-mcp`, since Keycloak does not register clients by itself unless you turn that on,
and the issuer must be reachable from where the client runs. Keycloak compares redirect URIs as written, so give
`acex-mcp` the exact callback of each client:

- Claude Code: `claude mcp add --transport http --client-id acex-mcp --callback-port 8080 acex https://mcp.example.com/mcp`,
  with `http://localhost:8080/callback` as a redirect URI. Log in with `/mcp` or `claude mcp login acex`.
- claude.ai, Claude Desktop and mobile: a custom connector with "your own OAuth client" `acex-mcp` and no secret, with
  `https://claude.ai/api/mcp/auth_callback` as a redirect URI.

**Limiting them.** Turn **Full scope allowed** off on `acex-aiops` and `acex-mcp`, and give each a scope mapping of
the client roles of `acex` it may have, for example `*.read` for an AI that only reads. The realm of the Docker Compose
setup does exactly that. A role the person has that is not in the scope does not reach the AI's token.

### Why do I get 403?

The token is valid but does not hold the permission the route needs, and the mode of that permission's group
(`ACEX_AUTHZ_MODE` or `ACEX_AUTHZ_OPERATIONS_MODE`) is `enforce`. The `detail` names the permission. Ask for a role that
holds it for your user or client. The log of the API names the roles the refused token did list: a role that is there
and still does not get in is not made of the permission.

## Inventory data

### How are nodes, hardware and management connections related?

A node (`node_instance`) ties them together:

- the **logical node** has the hostname, role, site and regions,
- the **asset** is the hardware: vendor, serial number, hardware model, OS and OS version. `asset_ref_type` says whether
  `asset_ref_id` points at one asset or at an asset cluster,
- the **management connections** say how to reach it: `target_ip`, `connection_type` (`ssh` or `telnet`) and `primary`.

References to credentials are shown as `id`, `name` and `credential_type` only.

| Endpoint | Returns |
|---|---|
| `GET /api/v1/inventory/node_instances` | a page of nodes with hostname, site, role, vendor, OS and management connections |
| `GET /api/v1/inventory/node_instances/{id}` | one node with its asset, logical node and management connections |
| `GET /api/v1/inventory/assets` | the hardware |
| `GET /api/v1/inventory/management_connections` | the connections |
| `GET /api/v1/inventory/logical_nodes` | the logical nodes |

An example, with made up values, from `GET /api/v1/inventory/node_instances/42`:

```json
{
  "id": 42,
  "admin_status": "active",
  "provision_status": "provisioned",
  "asset_ref_id": 17,
  "asset_ref_type": "asset",
  "asset": {
    "id": 17,
    "type": "asset",
    "vendor": "cisco",
    "os": "cisco_iosxe",
    "hardware_model": "C9300-48P",
    "serial_number": "FOC0000XXXX",
    "os_version": "17.9.4"
  },
  "logical_node": {"id": 9, "hostname": "sw-example-01", "role": "access", "site": "SITE-A", "regions": ["EMEA"]},
  "management_connections": [
    {"id": 31, "node_id": 42, "primary": true, "connection_type": "ssh", "target_ip": "192.0.2.10"}
  ],
  "credentials": [{"id": 3, "name": "network-read", "credential_type": "ssh"}],
  "created_by": "alice",
  "updated_by": "bob",
  "created_at": "2026-01-01T00:00:00Z",
  "updated_at": "2026-01-02T00:00:00Z"
}
```

### Which id identifies a node for good?

The `id` of the node (`node_instance`). The hostname is on the logical node, the address is on the management
connection and the hardware is pointed out by `asset_ref_id`, so the node keeps its `id` when any of them changes.

### Which management address should I use?

The connection with `primary: true`. A node's connections are returned with the primary one first. The address is
`target_ip`.

### Who created or last changed an object, and when?

Assets, asset clusters, sites, regions, availability zones, contacts, logical nodes, credentials, collection agents,
telemetry agents and management connections have `created_by`, `updated_by`, `created_at` and `updated_at`. A node has
`created_by` and `updated_by` beside the `created_at` and `updated_at` it had before. They are in every answer that shows
the object: the one to `POST` and `PATCH`, the read of one, the lists, and the asset, logical node and management
connections inside a node.

- The name is the `preferred_username` of the token, or its `sub` when the token has none. A request without an identity
  (the API in dev mode, and the ZTP routes that devices call) is `anonymous`. An object that ACEX creates on its own,
  outside a request, is `system`.
- The times are UTC.
- Only a change counts. A `PATCH` that sends the values the object already has is not one, and neither is what agents and
  ZTP write as part of their work: an agent fetching its manifest and acknowledging it, or the provisioning status of a
  node moving on. Changing which nodes or rules an agent covers, which assets a cluster holds or the fields of a
  credential is a change to that object.
- An object that existed before the fields has them empty (`null`) until someone changes it. Then `updated_by` and
  `updated_at` are filled, and `created_by` and `created_at` stay empty.
- They cannot be set. A value in the body of a `POST` or `PATCH` is ignored.

## Synchronisation

### How do I list and filter nodes?

`GET /api/v1/inventory/node_instances` takes these filters: `site`, `region`, `hostname`, `management_connection_ip`,
`role`, `vendor`, `os`, `admin_status`, `provision_status`, `logical_node_id` and `asset_ref_id`. `sort` (`id`,
`hostname`, `site`, `role`, `admin_status`, `provision_status`, `ip` or `ned_id`) and `order` (`asc` or `desc`) order
the answer, and `limit` (100 unless you ask for another) and `offset` page through it. The answer is:

```json
{"items": [], "total": 0, "limit": 100, "offset": 0}
```

### Can I fetch only what changed since the last synchronisation?

Not with a filter. Each node has `created_at` and `updated_at`. Fetch the list and compare `updated_at` with what you
stored last time. The other objects have them too, but their `updated_at` moves only when a person changes the object,
not when an agent or ZTP writes to it, so it is not a log of everything that happened to it.

### How are decommissioned and deleted nodes shown?

A decommissioned node stays in the list with `admin_status` `decommissioned`. Filter on `admin_status` to include or
leave it out. A node that is deleted (`DELETE`) is gone, with its management connections, so a node that was in your
last list and is not in this one has been deleted.

### Are there limits on page size or request rate?

None is enforced for nodes: `limit` is 100 unless you ask for more, and there is no cap or rate limit in the API. Choose a
page size that suits you, a few hundred is fine, and page with `offset` until you have `total` items.

## Where is the reference?

Every endpoint, parameter and response is in the OpenAPI document at `$API/api/v1/openapi.json`, and as a page you can
try things on at `$API/api/v1/docs`.
