"""What a caller of the API may be allowed to do.

The framework names the things that can be allowed, the permissions below, and says which route needs which: every
route needs one, except the few that only say what the installation is (see `acex.api.auth.ANY_TOKEN`). It names no
roles and does not say which people or services get a permission: whoever runs an installation makes the roles in their
identity provider, each a role made of permissions, and gives them out.

A token holds a permission when one of its roles is the permission, or a pattern that covers it: `*`, a prefix as
`operations.*`, or an ending as `*.read`. Where the identity provider cannot make a role of permissions,
`ACEX_AUTHZ_BUNDLES` names roles and what each holds, and such a role counts as what the settings list for it.

A permission ends in its verb. People read and write (`.read`, `.write`) and do what an area has more to allow
(`.reveal`, `.apply`, `.use`). What only machines do has verbs of its own, so that no pattern a person's role holds
(`*.read`, `*.write`) covers it: `.report`, to send in what a machine observed or the state of its work, whichever
machine collects it, `.connect`, to get a login to the infrastructure, and `.serve`, to serve SSH sessions as the
session proxy, which is handed the login of a device. A beginning (`operations.*`), which people are given for an area,
covers none that ends in `.serve`: only its own name, `*.serve` and `*` do.

    python -m acex.permissions table      the permissions as a table for the documentation
    python -m acex.permissions keycloak   the permissions as client roles, to import into a realm
"""

import json
import sys
from dataclasses import dataclass

#: The groups of routes, each checked in the mode of its setting (off, log, enforce). Everything that runs on or reads
#: from devices through operations, workflows and workers has a setting of its own; every other group follows
#: ACEX_AUTHZ_MODE.
CREDENTIALS = "credentials"
OPERATIONS = "operations"
AUDIT = "audit"
VULNERABILITIES = "vulnerabilities"
OBSERVABILITY = "observability"
OPER = "oper"
INVENTORY = "inventory"
COLLECTION = "collection"
GIT = "git"
ZTP = "ztp"
AI = "ai"
NOTIFICATIONS = "notifications"
SUPPORT = "support"
MODE_SETTINGS = {
    CREDENTIALS: "ACEX_AUTHZ_MODE",
    OPERATIONS: "ACEX_AUTHZ_OPERATIONS_MODE",
    AUDIT: "ACEX_AUTHZ_MODE",
    VULNERABILITIES: "ACEX_AUTHZ_MODE",
    OBSERVABILITY: "ACEX_AUTHZ_MODE",
    OPER: "ACEX_AUTHZ_MODE",
    INVENTORY: "ACEX_AUTHZ_MODE",
    COLLECTION: "ACEX_AUTHZ_MODE",
    GIT: "ACEX_AUTHZ_MODE",
    ZTP: "ACEX_AUTHZ_MODE",
    AI: "ACEX_AUTHZ_MODE",
    NOTIFICATIONS: "ACEX_AUTHZ_MODE",
    SUPPORT: "ACEX_AUTHZ_MODE",
}


#: The verbs of what only machines do: send in what they observed or the state of their work, get a login to the
#: infrastructure, and serve SSH sessions as the session proxy.
MACHINE_VERBS = ("report", "connect", "serve")


@dataclass(frozen=True)
class Permission:
    name: str
    #: What it lets a caller do, as a sentence that goes after "Allows to".
    summary: str
    group: str
    #: Hands out a login, or puts commands or configuration on devices.
    sensitive: bool = False

    @property
    def machine(self) -> bool:
        """For what only machines do, by its verb."""
        return self.name.rsplit(".", 1)[-1] in MACHINE_VERBS


_ALL = (
    # The inventory
    Permission(
        "nodes.read",
        "read the nodes, their assets, clusters and management connections, and their configurations",
        INVENTORY,
    ),
    Permission(
        "nodes.write", "create, change and delete nodes, assets, clusters and management connections", INVENTORY
    ),
    Permission("sites.read", "read the sites, regions and availability zones", INVENTORY),
    Permission(
        "sites.write",
        "create, change and delete regions, availability zones and sites, and decide where a site is",
        INVENTORY,
    ),
    Permission("contacts.read", "read the contacts and what they are assigned to", INVENTORY),
    Permission("contacts.write", "create, change, assign and delete contacts", INVENTORY),
    Permission("topology.read", "read the topology and where its nodes are drawn", INVENTORY),
    Permission("topology.write", "move and reset where the nodes of the topology are drawn", INVENTORY),
    Permission("platforms.read", "read the hardware platforms and which models are enabled", INVENTORY),
    Permission("platforms.write", "enable and disable hardware models", INVENTORY),
    Permission("policies.read", "read the software policies", INVENTORY),
    Permission("policies.write", "create, change and delete software policies", INVENTORY),
    Permission("compliance.read", "read how compliant the nodes are with their configuration and software", INVENTORY),
    Permission("drivers.read", "list the installed drivers and download their packages", INVENTORY),
    Permission(
        "configurations.read",
        "read the configuration components and compute configuration from them, which changes nothing",
        INVENTORY,
    ),
    Permission("configurations.report", "send the configuration a collector read from a node", INVENTORY),
    # Logins
    Permission(
        "credentials.read",
        "read the stored logins without their secrets, and which nodes and sites use them",
        CREDENTIALS,
    ),
    Permission(
        "credentials.write", "create, change and delete stored logins, and give them to nodes and sites", CREDENTIALS
    ),
    Permission("credentials.reveal", "read the stored login of a device in the clear", CREDENTIALS, sensitive=True),
    # Operations, workflows and the workers that run them
    Permission(
        "operations.read",
        "list the actions, the kinds of jobs, the changes of configuration and the tree of a patch",
        OPERATIONS,
    ),
    Permission("operations.execute", "run raw commands on devices", OPERATIONS, sensitive=True),
    Permission("operations.apply", "send a patch of configuration to devices", OPERATIONS, sensitive=True),
    Permission(
        "operations.session",
        "open an SSH session to a device through the agent of its site, with a certificate made for that session",
        OPERATIONS,
        sensitive=True,
    ),
    Permission(
        "operations.session.serve",
        "serve SSH sessions as the session proxy: take a session once, use the login of its node without showing it to "
        "anyone, write what is typed and close it",
        OPERATIONS,
        sensitive=True,
    ),
    Permission(
        "operations.session.review",
        "read which SSH sessions went through the session proxy and the lines that were typed in them",
        OPERATIONS,
        sensitive=True,
    ),
    # Every action registered today only reads (ping). An action that changes a device needs a permission of its own.
    Permission(
        "operations.inspect", "plan a patch and run the actions, which read from devices and change nothing", OPERATIONS
    ),
    Permission(
        "operations.runs.read",
        "list and read runs and their reports, which hold what the devices answered",
        OPERATIONS,
    ),
    Permission("operations.jobs", "list, read, queue again, cancel, delete and purge the jobs you started", OPERATIONS),
    # Not asked for by any route: a route that needs `operations.jobs` shows the jobs of everyone to whoever also holds
    # this, and the caller's own to the rest.
    Permission(
        "operations.jobs.all",
        "list, read, queue again, cancel, delete and purge the jobs other people started",
        OPERATIONS,
    ),
    Permission("workflows.read", "list and read workflow definitions, and check a graph", OPERATIONS),
    Permission(
        "workflows.write",
        "create, change and delete workflow definitions, which are stored commands",
        OPERATIONS,
        sensitive=True,
    ),
    Permission("workflows.run", "start, continue, stop and delete workflow runs", OPERATIONS),
    Permission("workflows.runs.read", "read a workflow run and the artifacts its steps leave", OPERATIONS),
    Permission("workflows.runs.browse", "list workflow runs and read what the nodes answered in a step", OPERATIONS),
    Permission("workers.connect", "receive the login to the message broker", OPERATIONS, sensitive=True),
    Permission("workers.report", "report the state and the result of a job", OPERATIONS),
    # The audit log
    Permission("audit.read", "read the audit log: who did what, and when", AUDIT),
    Permission("audit.sessions.read", "read what one session did, given its id, without who it was", AUDIT),
    Permission("audit.trail.write", "send the click trail of the web interface for one's own session", AUDIT),
    # Vulnerabilities
    Permission(
        "vulnerabilities.read",
        "read the vulnerabilities, what they apply to and what was decided about them",
        VULNERABILITIES,
    ),
    Permission(
        "vulnerabilities.write",
        "sync and triage vulnerabilities, choose what they are looked up for, and set the key of the lookup",
        VULNERABILITIES,
    ),
    Permission(
        "vulnerabilities.accept_risk",
        "grant a vulnerability an exception: no action needed until a date",
        VULNERABILITIES,
    ),
    # Telemetry and metrics
    Permission(
        "observability.read",
        "read the telemetry agents, the outputs and the Grafana dashboards and data sources",
        OBSERVABILITY,
    ),
    Permission(
        "observability.write", "create, change and delete telemetry agents, their nodes and their rules", OBSERVABILITY
    ),
    Permission("observability.report", "acknowledge, as a telemetry agent, the configuration it runs", OBSERVABILITY),
    Permission("observability.metrics.read", "read metrics, the time series that telemetry collects", OBSERVABILITY),
    Permission(
        "observability.secrets.reveal",
        "read what telemetry logs in with in the clear: SNMP communities and passwords, and the login to InfluxDB",
        OBSERVABILITY,
        sensitive=True,
    ),
    # Operational state, collected by drivers
    Permission("oper.read", "read the operational state that drivers last collected from the nodes", OPER),
    Permission("oper.report", "send the operational state a collector read from a node", OPER),
    # The collection agents
    Permission("collection.read", "read the collection agents and what each of them collects", COLLECTION),
    Permission(
        "collection.write", "create, change and delete collection agents, their nodes and their rules", COLLECTION
    ),
    Permission("collection.report", "acknowledge and send, as a collection agent, what it collected", COLLECTION),
    # Git repositories
    Permission("git.read", "read the git repositories, their files and their open merge requests", GIT),
    Permission("git.write", "add, change, sync and remove git repositories, and send merge requests", GIT),
    # Zero-touch provisioning
    Permission(
        "ztp.read", "read the zero-touch settings, the discovered devices, the calls and the DHCP configuration", ZTP
    ),
    Permission(
        "ztp.write",
        "change the zero-touch settings, approve or reject discovered devices, and enroll, provision, reset or cancel "
        "them",
        ZTP,
    ),
    # The AI assistant
    Permission("ai.read", "list the AI providers and their models", AI),
    Permission("ai.use", "ask the AI assistant, and have it analyse a configuration", AI),
    Permission(
        "ai.settings.write",
        "write the organization context: what every AI is told about the organization",
        AI,
    ),
    Permission("ai.agents.read", "read the AI agents (their persona, models, limits and identity) and the skills", AI),
    Permission(
        "ai.agents.write",
        "create, change and delete AI agents and skills, assign skills, set the secret of an agent's client and check "
        "its identity",
        AI,
    ),
    Permission(
        "ai.agents.runs.read",
        "read the runs of AI agents and their transcripts, which hold what the agents read",
        AI,
    ),
    Permission("ai.agents.run", "run an AI agent on a task now, and cancel its runs", AI),
    Permission(
        "ai.agents.report",
        "run the steps of AI agents' runs, as a worker: get an agent's token, ask for model rounds and write the "
        "transcript",
        AI,
        sensitive=True,
    ),
    # Notifications
    Permission("notifications.read", "read the notification destinations and the messages sent to them", NOTIFICATIONS),
    Permission(
        "notifications.write",
        "create, change, test and delete notification destinations, and set where they post and how they sign",
        NOTIFICATIONS,
    ),
    Permission(
        "notifications.report",
        "send notifications, as a worker: get where a message goes and what it says",
        NOTIFICATIONS,
        sensitive=True,
    ),
    # Support
    Permission("bug_reports.write", "send a bug report or a feature request", SUPPORT),
)

PERMISSIONS: dict[str, Permission] = {permission.name: permission for permission in _ALL}

#: The patterns worth a role of their own in the identity provider, each with what it gives. A pattern is one role in a
#: token however many permissions it covers.
PATTERNS = {
    "*": "Allows everything, also what only machines do.",
    "*.read": "Allows every permission that reads.",
    "*.write": "Allows every permission that writes.",
    "*.report": "Allows a machine to send in what it observed and the state of its work.",
}


#: What a beginning never covers. `operations.*` is what people who work under Operations are given, and the session
#: proxy's `operations.session.serve` starts with it, but it hands out the login of a device.
NOT_BY_A_BEGINNING = ".serve"


def matches(role: str, permission: str) -> bool:
    """Whether a role of a token that is a permission, or a pattern of them, covers `permission`: everything (`*`), a
    beginning (`operations.*`, but not what ends in `.serve`) or an ending (`*.read`)."""
    return (
        role == permission
        or role == "*"
        or (role.endswith(".*") and permission.startswith(role[:-1]) and not permission.endswith(NOT_BY_A_BEGINNING))
        or (role.startswith("*.") and permission.endswith(role[1:]))
    )


def expand(entries, where: str = "a list of permissions") -> frozenset[str]:
    """The permissions a list of names and patterns stands for. A name that is none of them, and a pattern that covers
    nothing, are mistakes that are better found when the API starts than when someone is refused."""
    if isinstance(entries, str):
        entries = [item.strip() for item in entries.split(",") if item.strip()]
    found: set[str] = set()
    for entry in entries:
        covered = {name for name in PERMISSIONS if matches(entry, name)}
        if not covered:
            raise ValueError(f"{where}: {entry!r} is not a permission. They are: {', '.join(PERMISSIONS)}")
        found |= covered
    return frozenset(found)


def resolve_bundles(bundles: dict[str, list[str]] | None = None) -> dict[str, frozenset[str]]:
    """The roles of the settings: role name to the permissions it holds. There are none unless the settings name
    some."""
    resolved: dict[str, frozenset[str]] = {}
    for name, entries in (bundles or {}).items():
        if name in PERMISSIONS or "*" in name:
            raise ValueError(
                f"ACEX_AUTHZ_BUNDLES: {name!r} is a permission or a pattern, which a token role already counts as; "
                "a bundle needs a name of its own"
            )
        resolved[name] = expand(entries, where=f"ACEX_AUTHZ_BUNDLES, role {name!r}")
    return resolved


def table() -> str:
    """The permissions as a Markdown table, for the documentation. The documentation is checked against this, so that
    it cannot say something else than the code does."""
    lines = ["| Permission | Allows to |", "|---|---|"]
    lines += [f"| `{p.name}` | {p.summary} |" for p in PERMISSIONS.values()]
    return "\n".join(lines)


def keycloak_roles(client: str = "acex") -> dict:
    """The permissions, and the patterns worth a role of their own, as client roles of `client`, in the format of
    Keycloak's partial import (Realm settings, Action, Partial import). A role of the realm made of some of them, a
    composite role, gives a token those permissions."""
    permissions = [{"name": p.name, "description": f"Allows to {p.summary}."} for p in PERMISSIONS.values()]
    patterns = [{"name": name, "description": description} for name, description in PATTERNS.items()]
    return {"ifResourceExists": "SKIP", "roles": {"client": {client: permissions + patterns}}}


def main(argv: list[str]) -> int:
    commands = {
        "table": lambda args: print(table()),
        "keycloak": lambda args: print(json.dumps(keycloak_roles(args[0] if args else "acex"), indent=2)),
    }
    if not argv or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return 2
    commands[argv[0]](argv[1:])
    return 0
