"""Acex — synchronous Python client for the ACE-X backend.

Usage:
    from acex_client import Acex

    with Acex(base_url="https://acex.local") as client:
        node = client.inventory.node_instances.get(1)
        print(node.hostname)

Namespaces:
    client.inventory         — sites, regions, availability_zones, contacts, assets,
                                asset_clusters, collection_agents, credentials,
                                logical_nodes, management_connections, node_instances,
                                contact_assignments
    client.observability     — agents (with bound outputs/rules/nodes), grafana, metrics (list, label_values, query)
    client.operations        — config_history, lldp
    client.oper              — kinds, list, get, upload (the latest snapshot of driver-read state per node and kind)
    client.compliance        — overview, node, site, region
    client.policies          — software (OS and versions to run per vendor or hardware model)
    client.config_components — catalog, generate, reconcile, translate, drivers
    client.cves             — CVE records (including batch ingestion)
    client.neds              — list, get, download
    client.ai                — ask, analyze (SSE-streamed) or None if backend
                              does not mount ai_ops
    client.ai_agents         — query, get, create, update, delete, verify (AI agents and their identity)
    client.ai_skills         — query, get, create, update, delete, import_markdown, export_markdown (SKILL.md skills)
    client.ai_chains         — query, set, reset (the models of the assistant and the analysis)
    client.tickets           — query, get, create, report, update, comment, events (through the ticket provider)
    client.system            — auth_config
    client.topology          — graph (links over layers, by region or site), layers
    client.workers           — connect, job_types, jobs (claim, succeed, fail, ...), ai_runs (step, round, events)
                               notifications (request)
    client.ztp_methods       — query, get, update (the NED and bootstrap login of each ZTP method)
    client.ztp_vendor_classes — query, create, update, delete (DHCP vendor class → ZTP method)
    client.ztp_dhcp_scopes   — query, create, update, delete (IPv4 networks the ZTP DHCP server serves)
    client.ztp_dhcp          — kea (the rendered Kea DHCPv4 config for ZTP)
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from acex_client.auth import AuthProvider, create_auth_provider
from acex_client.http import RestClient
from acex_client.resources.ai import Ai
from acex_client.resources.ai_agents import AIAgents
from acex_client.resources.ai_chains import AIChains
from acex_client.resources.ai_skills import AISkills
from acex_client.resources.compliance import Compliance
from acex_client.resources.config_components import ConfigComponents
from acex_client.resources.cve import Cves
from acex_client.resources.inventory import InventoryNamespace
from acex_client.resources.neds import Neds
from acex_client.resources.observability import ObservabilityNamespace
from acex_client.resources.oper import Oper
from acex_client.resources.operations import OperationsNamespace
from acex_client.resources.policies import PoliciesNamespace
from acex_client.resources.system import SystemNamespace
from acex_client.resources.tickets import Tickets
from acex_client.resources.topology import Topology
from acex_client.resources.workers import Workers
from acex_client.resources.ztp_dhcp import ZtpDhcp
from acex_client.resources.ztp_dhcp_scopes import ZtpDhcpScopes
from acex_client.resources.ztp_methods import ZtpMethods
from acex_client.resources.ztp_vendor_classes import ZtpVendorClasses


class Acex:
    def __init__(
        self,
        base_url: str = "http://127.0.0.1/",
        *,
        api_version: int = 1,
        verify: bool = True,
        auth: AuthProvider | None = None,
        timeout: float = 30.0,
        ned_interfaces: Iterable[int] | None = None,
        session_id: str | Callable[[], str | None] | None = None,
    ):
        """`session_id` is sent with every call to the API in the header `X-ACEX-Session`, so that the audit log and a
        bug report can tell what one session did. Left out, the client makes a random one that it keeps for its
        lifetime: one for each client instance. A function is asked on every call, for a server that serves several
        people with one client."""
        # Normalize base_url so concatenation with /api/v{ver} is safe.
        if not base_url.endswith("/"):
            base_url = base_url + "/"
        self.api_url = f"{base_url}api/v{api_version}"
        self.verify = verify
        self.timeout = timeout

        resolved_auth = auth or create_auth_provider(self.api_url, verify)
        self.rest = RestClient(self.api_url, resolved_auth, verify=verify, timeout=timeout, session_id=session_id)

        # Build all namespaces eagerly. Resources are cheap to construct; the
        # expensive work (HTTP) happens only on method calls.
        self.inventory = InventoryNamespace(self.rest)
        self.observability = ObservabilityNamespace(self.rest)
        self.operations = OperationsNamespace(self.rest)
        self.oper = Oper(self.rest)
        self.compliance = Compliance(self.rest)
        self.policies = PoliciesNamespace(self.rest)
        self.config_components = ConfigComponents(self.rest)
        self.cves = Cves(self.rest)
        self.neds = Neds(self.rest, ned_interfaces=ned_interfaces)
        self.system = SystemNamespace(self.rest)
        self.topology = Topology(self.rest)
        self.workers = Workers(self.rest)
        self.ztp_methods = ZtpMethods(self.rest)
        self.ztp_vendor_classes = ZtpVendorClasses(self.rest)
        self.ztp_dhcp_scopes = ZtpDhcpScopes(self.rest)
        self.ztp_dhcp = ZtpDhcp(self.rest)
        self.ai_agents = AIAgents(self.rest)
        self.ai_skills = AISkills(self.rest)
        self.ai_chains = AIChains(self.rest)
        self.tickets = Tickets(self.rest)

        # AI is optional — HEAD-probe /ai_ops/ai/ask/. If the backend doesn't
        # mount ai_ops, set self.ai to None so callers can `if client.ai:`.
        self.ai = self._probe_ai()

    def _probe_ai(self) -> Ai | None:
        """Return an Ai instance if /ai_ops/ai/ask/ responds, else None."""
        try:
            Ai(self.rest).ping()
            return Ai(self.rest)
        except Exception:
            return None

    @property
    def session_id(self) -> str | None:
        return self.rest.session_id

    def close(self) -> None:
        self.rest.close()

    def __enter__(self) -> Acex:
        return self

    def __exit__(self, *args) -> None:
        self.close()

    @classmethod
    def from_env(cls, base_url: str | None = None, **kwargs) -> Acex:
        """Construct an Acex client auto-configuring auth from environment.

        `base_url` defaults to the ACEX_BASE_URL env var. Other auth env vars
        (ACEX_ISSUER_URL, ACEX_CLIENT_ID, ACEX_CLIENT_SECRET or ACEX_CLIENT_KEY_FILE) are read by
        `create_auth_provider`. ACEX_VERIFY_SSL is read here and applied to
        both the RestClient and the auth provider (unless an explicit `verify`
        kwarg is passed, which takes precedence).
        """
        import os

        url = base_url or os.environ.get("ACEX_BASE_URL", "http://127.0.0.1/")
        if "verify" not in kwargs:
            env_verify = os.environ.get("ACEX_VERIFY_SSL")
            if env_verify is not None:
                kwargs["verify"] = env_verify.lower() != "false"
        return cls(base_url=url, **kwargs)


__all__ = ["Acex"]
