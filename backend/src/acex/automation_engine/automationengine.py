import logging.config
import warnings
from typing import TYPE_CHECKING

from acex.ai_agents import AIAgentManager
from acex.ai_agents.runs import AIRuns
from acex.ai_agents.skills import AISkillManager
from acex.ai_ops import AIOpsManager
from acex.ai_ops.chains import AIChains
from acex.ai_ops.organization import OrganizationContext
from acex.api.api import Api
from acex.audit import AuditLog, RequestRecorder
from acex.automation_engine.integrations import Integrations
from acex.compilers import ConfigCompiler
from acex.credentials.credential_manager import CredentialManager
from acex.credentials.vault_client import VaultClient
from acex.cve.cve_manager import CveManager
from acex.database import Connection, DatabaseManager
from acex.device_configs import DeviceConfigManager
from acex.git_sync import GitSyncManager
from acex.inventory import Inventory
from acex.jobs import JobManager
from acex.lldp.lldp_neighbor_manager import LldpNeighborManager
from acex.logging_config import build_logging_config
from acex.management_connections import ManagementConnectionManager
from acex.messaging import JobProducer
from acex.metrics.publisher import MetricsPublisher
from acex.metrics.service import MetricsService
from acex.metrics.writer import InfluxWriter
from acex.notifications import NotificationManager
from acex.oper.state import OperState
from acex.operations.runs import OperationRuns
from acex.platforms import HardwareModelManager
from acex.plugins import PluginManager
from acex.plugins.neds.manager import NEDManager
from acex.policies import SoftwarePolicyManager
from acex.settings import AIOpsSettings, InfluxDBOutput, OidcSettings, Settings, VaultSettings
from acex.tickets import TicketFeed, TicketManager, TicketNotifier, TicketProviders, TicketWork
from acex.topology import LldpTopologySource, TopologyPositions, TopologyService
from acex.workflows.library import WorkflowLibrary
from acex.workflows.runs import WorkflowRuns
from acex.ztp import (
    KeaConfigRenderer,
    ZtpCallManager,
    ZtpDhcpScopeManager,
    ZtpDiscoveryManager,
    ZtpMethodManager,
    ZtpPipelineManager,
    ZtpVendorClassManager,
)
from pydantic import SecretStr

if TYPE_CHECKING:
    from acex.plugins.integrations import IntegrationPluginBase, IntegrationPluginFactoryBase
    from fastapi import FastAPI


def _deprecated(old: str, new: str) -> None:
    warnings.warn(f"{old} is deprecated; {new}.", DeprecationWarning, stacklevel=3)


class AutomationEngine:
    def __init__(
        self,
        db_connection: "Connection|None" = None,
        assets_plugin: "IntegrationPluginBase|None" = None,
        logical_nodes_plugin: "IntegrationPluginBase|None" = None,
        contacts_plugin: "IntegrationPluginBase|None" = None,
        dev_mode: bool | None = None,
        settings: "Settings|None" = None,
        configure_logging: bool = False,
    ):
        """Build the engine.

        `settings` holds every plain value the engine runs with (see
        acex.settings). Left out, it is read from the environment. Plugins
        are code rather than values, so they are passed here or registered
        with add_integration().

        `db_connection` overrides `settings.db` with a ready-made Connection.
        `dev_mode` is deprecated in favour of `Settings(dev=True)`.

        `configure_logging` enables timestamped console logging and replaces
        the process-wide logging configuration. Disabled by default.
        """
        if dev_mode is not None:
            _deprecated("AutomationEngine(dev_mode=...)", "pass settings=Settings(dev=...) instead")
            if settings is not None:
                raise TypeError("Pass dev mode in settings, not both settings= and dev_mode=")
            settings = Settings(dev=dev_mode)
        self.settings = settings if settings is not None else Settings()

        if configure_logging:
            logging.config.dictConfig(build_logging_config(dev=self.settings.dev))

        if db_connection is None:
            db = self.settings.db
            db_connection = Connection(
                backend=db.backend,
                dbname=db.name,
                user=db.user,
                password=db.password.get_secret_value(),
                host=db.host,
                port=db.port,
            )

        self.api = Api()
        self.plugin_manager = PluginManager()
        self.integrations = Integrations(self.plugin_manager)
        self.db = DatabaseManager(db_connection)
        self.audit = AuditLog(self.db)
        self.audit_requests = RequestRecorder(self.settings.audit, self.db)
        self.cves = CveManager(self.db)
        self.config_compiler = ConfigCompiler(self.db)
        self.mgmt_con_manager = ManagementConnectionManager(self.db)
        self.software_policies = SoftwarePolicyManager(self.db)
        # What the administrators tell every AI about the organization.
        self.organization_context = OrganizationContext(self.db)
        # The chains of models of the assistant and the analysis, when chosen in ACE-X instead of the environment's.
        self.ai_chains = AIChains(self.db, self.settings, self.audit)
        # The skills of the AI, and whom each is assigned to.
        self.ai_skills = AISkillManager(self.db)
        self.hardware_models = HardwareModelManager(self.db)
        self.influxdb_settings = self.settings.influxdb
        # Nothing connects to RabbitMQ until the first job is published.
        self.jobs = JobManager(self.db, JobProducer(self.settings.rabbitmq))
        self.ztp_discoveries = ZtpDiscoveryManager(self.db, self.hardware_models)
        self.ztp_calls = ZtpCallManager(self.db, self.jobs)
        self.ztp_methods = ZtpMethodManager(self.db)
        self.ztp_vendor_classes = ZtpVendorClassManager(self.db)
        self.ztp_dhcp_scopes = ZtpDhcpScopeManager(self.db)
        self.ztp_kea = KeaConfigRenderer(self.ztp_methods, self.ztp_vendor_classes, self.ztp_dhcp_scopes)
        self.ztp_pipeline = ZtpPipelineManager(self.db, self.ztp_discoveries, self.jobs, self.settings.ztp)

        # create plugin instances.
        if assets_plugin is not None:
            self.plugin_manager.register_type_plugin("assets", assets_plugin)

        if logical_nodes_plugin is not None:
            self.plugin_manager.register_type_plugin("logical_nodes", logical_nodes_plugin)

        if contacts_plugin is not None:
            self.plugin_manager.register_type_plugin("contacts", contacts_plugin)

        # Create Inventory
        self.inventory = Inventory(
            db_connection=self.db,
            hardware_models=self.hardware_models,
            assets_plugin=self.plugin_manager.get_plugin_for_object_type("assets"),
            logical_nodes_plugin=self.plugin_manager.get_plugin_for_object_type("logical_nodes"),
            contacts_plugin=self.plugin_manager.get_plugin_for_object_type("contacts"),
            config_compiler=self.config_compiler,
            integrations=self.integrations,
            influxdb_settings=self.influxdb_settings,
        )

        # Create DeviceConfigManager
        self.device_config_manager = DeviceConfigManager(self.db, self.inventory)

        # Create LldpNeighborManager
        self.lldp_neighbor_manager = LldpNeighborManager(self.db)

        # Metrics, read from the store the telemetry writes to, and the operational state drivers collect.
        self.metrics = MetricsService(
            self.influxdb_settings, self.inventory.node_instances, registry=self.inventory.telemetry_registry
        )
        self.oper = OperState(self.db, self.inventory.node_instances, self.lldp_neighbor_manager)
        # What ACEX writes to InfluxDB itself: each change of configuration where it came from, compliance, the
        # inventory and the CVEs. The compliance router adds compliance when it makes its service.
        self.metrics_publisher = MetricsPublisher(self.db, InfluxWriter(self.influxdb_settings), self.cves)
        self.device_config_manager.on_changed.append(self.metrics_publisher.config_changed)

        # Topology over layers of links; LLDP/CDP is the only layer so far.
        self.topology = TopologyService(self.db, [LldpTopologySource()])
        self.topology_positions = TopologyPositions(self.db)

        # Workflows: saved steps and workflows, and the runs the backend moves on as their jobs finish.
        self.workflows = WorkflowLibrary(self.db)
        operations = OperationRuns(self.jobs, self.inventory.node_instances, NEDManager())
        self.workflow_runs = WorkflowRuns(self.jobs, self.workflows, operations)

        # Built in create_app() from settings.credentials
        self.credential_manager = None
        # Built in create_app(), with the credential manager it reads tokens through.
        self.git_sync = None
        # Built in create_app(), with the credential manager that keeps the secrets of the agents' clients.
        self.ai_agents = None
        # Built in create_app(), with the agents it runs.
        self.ai_runs = None
        # Built in create_app(), with the credential manager that keeps the destinations' URLs.
        self.notifications = None
        # Built in create_app(), with the notifications it sends and the agents it knows.
        self.tickets = None
        self.ticket_feed = None

        self._run_migrations()

    @property
    def dev_mode(self) -> bool:
        return self.settings.dev

    def _run_migrations(self):
        """
        Apply Alembic migrations up to head, use on startup.
        """
        self.db.upgrade()

    def _build_credential_manager(self):
        creds = self.settings.credentials
        vault_client = None
        if creds.vault.configured:
            vault = creds.vault
            vault_client = VaultClient(
                url=vault.addr,
                token=vault.token.get_secret_value() if vault.token else None,
                role_id=vault.role_id,
                secret_id=vault.secret_id.get_secret_value() if vault.secret_id else None,
                verify=vault.verify,
                k8s_role=vault.k8s_role,
                k8s_mount=vault.k8s_mount,
                k8s_token_path=vault.k8s_token_path,
            )
        key = creds.encryption_key.get_secret_value() if creds.encryption_key else None
        self.credential_manager = CredentialManager(self.db, key, vault_client=vault_client)

    def create_app(self) -> "FastAPI":
        """
        This is the method that creates the full API.

        Refuses (UnsafeConfiguration) to build an app that would be exposed
        without auth or trust every origin, unless settings.dev is set.
        """
        self.settings.check()
        self._build_credential_manager()
        self.inventory.telemetry_registry.credential_manager = self.credential_manager
        self.inventory.credential_manager = self.credential_manager
        # Reads its tokens through the credential manager, so it is built with it.
        self.git_sync = GitSyncManager(self.db, self.config_compiler, self.credential_manager, self.settings.git_sync)
        # Keeps the secrets of the agents' clients in the credential manager, so it is built with it too.
        self.ai_agents = AIAgentManager(self.db, self.credential_manager, self.settings.ai_ops)
        # Keeps the destinations' URLs in the credential manager too, and listens for its deliveries' jobs.
        if self.notifications is not None:
            self.jobs.on_finished.remove(self.notifications.finished)
        self.notifications = NotificationManager(
            self.db, self.credential_manager, self.jobs, self.settings.notifications
        )
        # The tickets, through the one provider the settings choose; their happenings go to the notifications.
        self.tickets = TicketManager(
            self.db,
            TicketProviders(self.db).make(self.settings.tickets.provider),
            TicketNotifier(self.db, self.notifications, self.settings.notifications),
            self.ai_agents,
        )
        # What changes in the system that keeps the tickets, learned to act on it as on changes made through ACE-X.
        self.ticket_feed = TicketFeed(self.tickets, self.settings.tickets)
        if self.ai_runs is not None:
            self.jobs.on_finished.remove(self.ai_runs.finished)
        self.ai_runs = AIRuns(
            self.db,
            self.jobs,
            self.ai_agents,
            self.ai_skills,
            self.current_ai,
            self.settings.ai_ops,
            self.notifications,
            self.settings.notifications,
        )
        # The AI agents work the tickets assigned to them, a run for each turn.
        self.tickets.work = TicketWork(self.tickets, self.ai_runs, self.settings.tickets)
        self.ai_runs.on_ended.append(self.tickets.work.ended)
        self.ai_runs.ticket_of = self.tickets.work.ticket_of
        if not hasattr(self, "ai_ops_manager") and self.settings.ai_ops.enabled:
            self.ai_ops_manager = AIOpsManager(
                settings=self.settings.ai_ops,
                organization=self.organization_context.text,
                skills=self.ai_skills.for_all_ai,
                chains=self.ai_chains.chain_for,
            )
        if hasattr(self, "ai_ops_manager") and self.settings.authenticated and not self.settings.ai_ops.token_exchange:
            logging.getLogger("acex.ai_ops").warning(
                "The AI assistant will answer no one: OIDC is on, and it needs a client to exchange tokens with. Set "
                "ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_ID and ACEX_AI_OPS_TOKEN_EXCHANGE__CLIENT_SECRET."
            )
        return self.api.create_app(self)

    def current_ai(self) -> "AIOpsManager | None":
        """The AI, or None while no provider is configured."""
        return getattr(self, "ai_ops_manager", None)

    # ------------------------------------------------------------------
    # Code-level configuration: things only an integrator's app.py can express
    # ------------------------------------------------------------------

    def add_configmap_dir(self, dir_path: str):
        self.config_compiler.add_config_map_path(dir_path)

    def register_datasource_plugin(self, name: str, plugin_factory: "IntegrationPluginFactoryBase"):
        self.plugin_manager.register_generic_plugin(name, plugin_factory)

    def add_audit_target(self, target):
        """Add somewhere to write the calls the audit log records (see `Settings.audit`): an object with
        `write(records)`, which gets a list of `RequestRecord` and may block."""
        self.audit_requests.add_target(target)

    def add_integration(self, name, integration):
        """
        Adds an integration.
        """
        print(f"Adding integration {name} with plugin: {integration}")
        self.plugin_manager.register_generic_plugin(name, integration)

    # ------------------------------------------------------------------
    # Deprecated setters. Each value now lives in Settings; these write into
    # self.settings so existing app.py files keep working for a release.
    # ------------------------------------------------------------------

    def set_encryption_key(self, key: str):
        """Deprecated: use Settings(credentials={"encryption_key": ...}) or ACEX_CREDENTIALS_ENCRYPTION_KEY."""
        _deprecated(
            "set_encryption_key()",
            'use Settings(credentials={"encryption_key": ...}) or ACEX_CREDENTIALS_ENCRYPTION_KEY',
        )
        self.settings.credentials.encryption_key = SecretStr(key)

    def set_vault(self, url: str, token: str = None, role_id: str = None, secret_id: str = None, verify: bool = True):
        """Deprecated: use Settings(credentials={"vault": {...}}) or VAULT_*."""
        _deprecated("set_vault()", 'use Settings(credentials={"vault": {...}}) or VAULT_* env vars')
        self.settings.credentials.vault = VaultSettings(
            addr=url, token=token, role_id=role_id, secret_id=secret_id, verify=verify
        )

    def set_oidc(self, issuer_url: str, audience: str = "acex", jwks_ttl: int = 3600, verify_ssl: bool = True):
        """Deprecated: use Settings(oidc={...}) or OIDC_*."""
        _deprecated("set_oidc()", "use Settings(oidc={...}) or OIDC_* env vars")
        self.settings.oidc = OidcSettings(
            issuer_url=issuer_url, audience=audience, jwks_ttl=jwks_ttl, verify_ssl=verify_ssl
        )

    def add_cors_allowed_origin(self, origin: str):
        """Deprecated: use Settings(cors={"allowed_origins": [...]}) or ACEX_CORS_ALLOWED_ORIGINS."""
        _deprecated(
            "add_cors_allowed_origin()",
            'use Settings(cors={"allowed_origins": [...]}) or ACEX_CORS_ALLOWED_ORIGINS',
        )
        cors = self.settings.cors
        # The first explicit origin replaces a dev-mode "*" default.
        origins = cors.allowed_origins if "allowed_origins" in cors.model_fields_set else []
        cors.allowed_origins = [*origins, origin]

    def ai_ops(
        self,
        enabled: bool = False,
        providers: list[dict] = None,
        chains: dict[str, list[str]] = None,
        mcp_server_url: str = None,
    ):
        """Deprecated: use Settings(ai_ops=AIOpsSettings(...)) or ACEX_AI_OPS_* env vars."""
        _deprecated("ai_ops()", "use Settings(ai_ops=AIOpsSettings(...)) or ACEX_AI_OPS_* env vars")
        if not enabled:
            return None

        given = {
            "providers": {p["name"]: p for p in providers} if providers is not None else None,
            "chains": chains,
            "mcp_server_url": mcp_server_url,
        }
        settings = AIOpsSettings(**{key: value for key, value in given.items() if value is not None})
        if not settings.enabled:
            raise ValueError(
                "AI Ops is enabled, but no provider is configured. Pass providers= and chains= "
                "to ae.ai_ops(), or set ACEX_AI_OPS_* env vars (see docs/examples/ai_ops.md)."
            )
        self.settings.ai_ops = settings
        self.ai_ops_manager = AIOpsManager(
            settings=settings,
            organization=self.organization_context.text,
            skills=self.ai_skills.for_all_ai,
            chains=self.ai_chains.chain_for,
        )

    def set_influxdb(self, url: str, version: str = "v3", **output):
        """Deprecated: use Settings(influxdb=InfluxDBSettings(...)) or ACEX_INFLUXDB_*.

        Replace the backend-default InfluxDB outputs with a single one. Takes
        the fields of InfluxDBOutput (token, organization, bucket, ...).
        """
        _deprecated("set_influxdb()", "use Settings(influxdb=InfluxDBSettings(...)) or ACEX_INFLUXDB_* env vars")
        self._set_primary_influxdb(url=url, version=version, **output)
        self.influxdb_settings.extra_outputs = []

    def add_influxdb(self, url: str, version: str = "v3", **output):
        """Deprecated: use Settings(influxdb=InfluxDBSettings(extra_outputs=[...])).

        Append one more backend-default InfluxDB output.
        """
        _deprecated("add_influxdb()", "use Settings(influxdb=InfluxDBSettings(extra_outputs=[...]))")
        if self.influxdb_settings.primary_output is None:
            self._set_primary_influxdb(url=url, version=version, **output)
        else:
            self.influxdb_settings.extra_outputs.append(InfluxDBOutput(url=url, version=version, **output))

    def _set_primary_influxdb(self, **output):
        # Validated as a whole output first, so a bad value is rejected
        # before anything is changed.
        primary = InfluxDBOutput(**output)
        for name, value in primary.model_dump().items():
            setattr(self.influxdb_settings, name, value)
