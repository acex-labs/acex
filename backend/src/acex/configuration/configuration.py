import os
import sys
from string import Template

from acex.config_map import ConfigMap
from acex.configuration.components.acl import Ipv4Acl, Ipv4AclEntry, Ipv6Acl, Ipv6AclEntry
from acex.configuration.components.augments import Augment
from acex.configuration.components.cdp import (
    CdpConfig,
)
from acex.configuration.components.interfaces import (
    # Physical,
    FrontpanelPort,
    HsrpGroup,
    InterfaceTemplate,
    LagInterface,
    Loopback,
    ManagementPort,
    Subinterface,
    Svi,
    Tunnel,
    VrrpGroup,
)
from acex.configuration.components.ipsec import IpsecTunnel
from acex.configuration.components.lacp import LacpConfig
from acex.configuration.components.lldp import (
    LldpConfig,
)
from acex.configuration.components.network_instances import L2Domain, L3Vrf, NetworkInstance
from acex.configuration.components.routing import StaticRoute, StaticRouteNextHop
from acex.configuration.components.sampling.netflow import (
    NetflowCollector,
    NetflowExporter,
    NetflowExporterOptions,
    NetflowGlobalConfig,
    NetflowRecord,
    NetflowRecordIpv4Match,
)
from acex.configuration.components.sampling.sflow import SfloGlobalConfig, SflowCollector
from acex.configuration.components.spanning_tree import (
    SpanningTreeGlobal,
    SpanningTreeMSTP,
    SpanningTreeMstpInstance,
    SpanningTreeRapidPVST,
    SpanningTreeRSTP,
)
from acex.configuration.components.system import (
    Contact,
    DomainName,
    HostName,
    Location,
    LoginBanner,
    MotdBanner,
    SystemConfig,
)
from acex.configuration.components.system.aaa import (
    LocalUser,
    aaaAccountingConfig,
    aaaAccountingEvents,
    aaaAccountingMethods,
    aaaAuthenticationConfig,
    aaaAuthenticationMethods,
    aaaAuthorizationConfig,
    aaaAuthorizationEvents,
    aaaAuthorizationMethods,
    aaaGlobal,
    aaaRadius,
    aaaServerGroup,
    aaaTacacs,
)
from acex.configuration.components.system.clock import Clock
from acex.configuration.components.system.dhcp import DhcpRelayServer, DHCPSnooping
from acex.configuration.components.system.dns import DnsServer
from acex.configuration.components.system.logging import (
    Console,
    FileLogging,
    LoggingConfig,
    LoggingEvent,
    RemoteServer,
    VtyLine,
)
from acex.configuration.components.system.ntp import NtpServer
from acex.configuration.components.system.services import Services
from acex.configuration.components.system.snmp import (
    SnmpCommunity,
    SnmpGlobal,
    SnmpGroup,
    SnmpServer,
    SnmpTrap,
    SnmpUser,
    SnmpView,
    SnmpViewOid,
)
from acex.configuration.components.system.ssh import AuthorizedKey, SshServer
from acex.configuration.components.system.vtp import Vtp
from acex.configuration.components.vlan import Vlan
from acex_devkit.models import AttributeValue, ExternalValue
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    Reference,
    ReferenceFrom,
    ReferenceTo,
    RenderedReference,
)
from acex_devkit.models.config_origin import ComponentOrigin
from pydantic import BaseModel


class Configuration:
    # Mapping from component type to path in composed configuration
    # Note that some paths are containers, like interfaces where the component also
    # must be referenced using its name attribute
    COMPONENT_MAPPING = {
        AuthorizedKey: "system.ssh.host_keys",
        SystemConfig: "system.config",
        HostName: "system.config.hostname",
        Contact: "system.config.contact",
        Location: "system.config.location",
        DomainName: "system.config.domain_name",
        LoginBanner: "system.config.login_banner",
        MotdBanner: "system.config.motd_banner",
        DnsServer: "system.dns.dns_servers",
        RemoteServer: "system.logging.remote_servers.servers",
        Console: "system.logging.console",
        Clock: "system.clock.config",
        VtyLine: "system.logging.vty.lines",
        LoggingConfig: "system.logging.config",
        FileLogging: "system.logging.files.files",
        LoggingEvent: "system.logging.events.events",
        SnmpGlobal: "system.snmp.config",
        SnmpUser: "system.snmp.users",
        SnmpServer: "system.snmp.trap_servers",
        SnmpCommunity: "system.snmp.communities",
        SnmpTrap: "system.snmp.trap_events",
        SnmpView: "system.snmp.views",
        SnmpViewOid: Template("system.snmp.views.${view}.oids"),
        SnmpGroup: "system.snmp.groups",
        aaaGlobal: "system.aaa.config",
        aaaServerGroup: "system.aaa.server_groups",
        aaaTacacs: Template("system.aaa.server_groups.${server_group}.tacacs"),
        aaaRadius: Template("system.aaa.server_groups.${server_group}.radius"),
        aaaAuthenticationConfig: "system.aaa.authentication.config",
        LocalUser: "system.aaa.authentication.users",
        aaaAuthenticationMethods: "system.aaa.authentication.config.methods",
        aaaAuthorizationConfig: "system.aaa.authorization.config",
        aaaAuthorizationMethods: "system.aaa.authorization.config.methods",
        aaaAuthorizationEvents: "system.aaa.authorization.config.events",
        aaaAccountingConfig: "system.aaa.accounting.config",
        aaaAccountingMethods: "system.aaa.accounting.config.methods",
        aaaAccountingEvents: "system.aaa.accounting.config.events",
        LacpConfig: "lacp.config",
        # LacpInterfaces: "lacp.interfaces",
        # LacpConfgi: "lacp.config",
        Loopback: "interfaces",
        # Physical: "interfaces",
        FrontpanelPort: "interfaces",
        LagInterface: "interfaces",
        ManagementPort: "interfaces",
        Subinterface: "interfaces",
        Tunnel: "interfaces",
        IpsecTunnel: "ipsec.tunnels",
        InterfaceTemplate: "interface_templates",
        NetworkInstance: "network_instances",
        L2Domain: "network_instances",
        L3Vrf: "network_instances",
        Vlan: Template("network_instances.${network_instance}.vlans"),
        StaticRoute: Template("network_instances.${network_instance}.protocols.static_routes"),
        StaticRouteNextHop: Template(
            "network_instances.${network_instance}.protocols.static_routes.${static_route}.next_hops"
        ),
        Svi: Template("interfaces"),
        HsrpGroup: Template("interfaces.${interface}.hsrp_groups"),
        VrrpGroup: Template("interfaces.${interface}.vrrp_groups"),
        NtpServer: "system.ntp.servers",
        SshServer: "system.ssh.config",
        SpanningTreeGlobal: "stp.config",
        SpanningTreeRSTP: "stp.rstp.config",
        SpanningTreeMSTP: "stp.mstp.config",
        SpanningTreeMstpInstance: "stp.mstp.mst_instances",
        SpanningTreeRapidPVST: "stp.rapidpvst.vlan",
        Ipv4Acl: "acl.ipv4_acls",
        Ipv4AclEntry: Template("acl.ipv4_acls.${ipv4_acl}.acl_entries"),
        Ipv6Acl: "acl.ipv6_acls",
        Ipv6AclEntry: Template("acl.ipv6_acls.${ipv6_acl}.acl_entries"),
        Vtp: "system.vtp.config",
        DHCPSnooping: "system.dhcp.snooping",
        DhcpRelayServer: "system.dhcp.relay.relay_servers",
        LldpConfig: "lldp",
        CdpConfig: "cdp",
        Services: "system.services.config",
        NetflowGlobalConfig: "sampling.netflow.config",
        NetflowCollector: "sampling.netflow.collectors",
        NetflowExporter: "sampling.netflow.exporters",
        NetflowExporterOptions: Template("sampling.netflow.exporters.${netflow_exporter}.options"),
        NetflowRecord: "sampling.netflow.records",
        NetflowRecordIpv4Match: Template("sampling.netflow.records.${netflow_record}.match_ipv4"),
        SfloGlobalConfig: "sampling.sflow.config",
        SflowCollector: "sampling.sflow.collectors",
    }

    # Reverse mapping from attribute name to path for __getattr__
    ATTRIBUTE_TO_PATH = {
        "hostname": "system.config.hostname",
        "contact": "system.config.contact",
        "location": "system.config.location",
        "domain_name": "system.config.domain_name",
        "login_banner": "system.config.login_banner",
        "motd_banner": "system.config.motd_banner",
    }

    def __init__(self, logical_node_id, source_roots: list[str] | None = None):
        self.composed = ComposedConfiguration()
        self.logical_node_id = logical_node_id
        # Config map directories, so a component's origin can name its file relative to one.
        self.source_roots = source_roots or []

        # Where each component was added from, by id(component), and where as_model() last placed it.
        self._sites: dict[int, tuple[str | None, str | None, int | None]] = {}
        self._placements: list[tuple[list[str], object]] = []

        # Komponenter lagras som objekt, mappade till sin position
        self._components = []  # Lagra alla Reference object. Läggs till efter att komponenter lagts till
        self._references = []

        # Augments are routed to a separate list and materialized on
        # target.augments during as_model(). Tracked separately because they
        # don't follow the normal COMPONENT_MAPPING path.
        self._augments = []
        self._augment_keys = set()  # (target_path, aug_type) for conflict detection

    def _get_nested_component(self, path: str):
        """Get a nested attribute using dot notation path."""
        obj = self.composed
        parts = path.split(".")
        for part in parts:
            obj = getattr(obj, part)
        return obj

    def _set_attr_ptr_on_attributes(self, component):
        """
        Set attr_ptr metadata on externalValue attributes of the component.
        # TODO: If singleAttribute class, implementsmart logic to not use key 'value'?
        """
        # example: logical_nodes.0.ethernetCsmacd.if0.ipv4
        if component.name is not None:
            base_path = f"logical_nodes.{self.logical_node_id}.{component.type}.{component.name}"
        else:
            base_path = f"logical_nodes.{self.logical_node_id}.{component.type}"

        for k, _v in component.model.model_dump().items():
            attribute_value = getattr(component.model, k)
            if isinstance(attribute_value, AttributeValue):
                if attribute_value is not None and isinstance(attribute_value.value, ExternalValue):
                    attribute_value.metadata["attr_ptr"] = f"{base_path}.{k}"

    def _lookup_mapping(self, component):
        """Resolve a component's path via COMPONENT_MAPPING."""
        return self.COMPONENT_MAPPING.get(type(component))

    # Abstract base classes that are never placed directly in COMPONENT_MAPPING.
    # Subclasses of these (e.g. FrontpanelPort(Interface)) must be mapped
    # individually.
    _ABSTRACT_COMPONENT_BASES = frozenset(
        {
            "ConfigComponent",
            "Interface",
            "FirstHopGroup",
            "Augment",
            "Routing",
        }
    )

    @classmethod
    def _all_concrete_subclasses(cls, base):
        """Recursively collect all non-abstract subclasses of `base`."""
        result = []
        for sub in base.__subclasses__():
            if sub.__name__ in cls._ABSTRACT_COMPONENT_BASES:
                result.extend(cls._all_concrete_subclasses(sub))
                continue
            result.append(sub)
            result.extend(cls._all_concrete_subclasses(sub))
        return result

    @classmethod
    def unmapped_components(cls):
        """Return list of concrete ConfigComponent subclasses missing from
        COMPONENT_MAPPING. Empty list means everything is wired. An augment has no path of its own: it is placed
        on its target.

        Called by tests and by validate_component_mapping() at import time.
        """
        from acex.configuration.components.base_component import ConfigComponent

        all_subs = {
            c
            for c in cls._all_concrete_subclasses(ConfigComponent)
            if c.__name__ not in cls._ABSTRACT_COMPONENT_BASES and not issubclass(c, Augment)
        }
        return sorted([c.__name__ for c in all_subs if c not in cls.COMPONENT_MAPPING])

    @classmethod
    def validate_component_mapping(cls):
        """Warn (not raise) if any concrete ConfigComponent subclass is missing
        from COMPONENT_MAPPING. Called at class-definition time below.
        """
        import logging as _logging

        missing = cls.unmapped_components()
        if missing:
            _logger = _logging.getLogger("acex.configuration")
            _logger.warning(
                "ConfigComponent subclasses missing from COMPONENT_MAPPING: %s. "
                "These will raise ValueError at runtime if used in a config map.",
                ", ".join(missing),
            )

    def _get_component_path(self, component) -> str:
        mapped_path = self._lookup_mapping(component)
        return self._render_path(component, mapped_path)

    def _render_path(self, component, mapped_path: str):
        """
        The mapped path can either be a pure string,
        or it can be a string.Template. If the latter, we need
        to extract the variables and fetch corresponding values which
        is expected to be attributeValues of the component itself.
        """

        if isinstance(mapped_path, Template):
            vars_needed = [
                m.group("named") or m.group("braced")
                for m in mapped_path.pattern.finditer(mapped_path.template)
                if m.group("named") or m.group("braced")
            ]

            value_map = {}
            for v in vars_needed:
                if hasattr(component.model, v):
                    av = getattr(component.model, v)
                    value_map[v] = av.value

            mapped_path = mapped_path.substitute(value_map)
        return mapped_path

    def _pop_all_references(self, component):
        """
        Pops all references and stores them in a flat list instead.
        Source of the reference must always be an attribute, destination
        can be an object.
        --> self._references
        """
        for k, v in component.kwargs.items():
            if isinstance(v, (ReferenceFrom, ReferenceTo)):
                self_component_path = self._lookup_mapping(component)
                rendered_self_component_path = self._render_path(component, self_component_path)

                # use key if item in dict
                if rendered_self_component_path.endswith(".config"):
                    self_path = f"{rendered_self_component_path}"
                else:
                    self_path = f"{rendered_self_component_path}.{component.name}"

                if isinstance(v, ReferenceTo):
                    # if self is the source, the source must be an attribute.
                    ri = RenderedReference(from_ptr=f"{self_path}.{k}", to_ptr=v.pointer)
                elif isinstance(v, ReferenceFrom):
                    ri = RenderedReference(from_ptr=v.pointer, to_ptr=f"{self_path}")
                self._references.append(ri)

    def add(self, component):
        """
        Add a configuration component to the composed configuration.
        Handles both dict-based and single-value components, sets external refs, and logs actions.
        Returns the added value or raises ValueError on error.
        """
        # Augments are routed separately — they're materialized on their
        # target's `augments` slot rather than placed at a tree path.
        if isinstance(component, Augment):
            key = (component._target_path, component.type, component.name)
            if key in self._augment_keys:
                raise ValueError(
                    f"Duplicate augment {component.type!r} on {component._target_path}"
                    + (f" (name={component.name!r})" if component.name else "")
                )
            self._augment_keys.add(key)
            self._augments.append(component)
            return

        if self._lookup_mapping(component) is None:
            raise ValueError(f"Unknown component type: {type(component).__name__}")

        self._sites[id(component)] = self._call_site()

        # pop references
        self._pop_all_references(component)

        # ref is used to reference the absolute path of each attribute:
        self._set_attr_ptr_on_attributes(component)

        # modellen för composed talar om ifall vi behöver ett key för componenten:
        # Fix composite path for mapped objects.
        composite_path = self._get_component_path(component)

        if composite_path is not None:
            # lägger till komponenten i en flat list i en tuple med path.
            self._components.append((composite_path, component))

    def as_model(self) -> BaseModel:

        # Dont edit the actual composed model, we make a model from a copy
        config = self.composed.model_copy()

        # Apply all values from components to the composed model.
        # Parent paths must be created before child paths (e.g. ACL before ACL entries).
        components = sorted(self._components, key=lambda item: item[0].count("."))
        self._placements = []
        for path, component in components:
            # Set metadata of the component
            if hasattr(component.model, "metadata"):
                component.model.metadata.type = component.type

            # Traverse the composed object to the ptr for the obj.
            path_parts = path.split(".")
            attribute_name = path_parts.pop()

            # First place the pointer on the attribute key
            ptr = config
            for part in path_parts:
                if isinstance(ptr, dict):
                    ptr = ptr.get(part)
                elif hasattr(ptr, part):
                    ptr = getattr(ptr, part)
                else:
                    raise Exception(f"Component pointer invalid for component: {component}, path: {path_parts}")

            # Get value of the pointer
            if isinstance(ptr, dict):
                value = ptr.get(attribute_name)
            else:
                value = getattr(ptr, attribute_name)

            # Unwrap single-attribute wrapper models (e.g. SingleAttributeString → AttributeValue)
            model_value = component.model
            model_fields = type(component.model).model_fields
            if len(model_fields) == 1 and "value" in model_fields and isinstance(component.model.value, AttributeValue):
                model_value = component.model.value

            # If the value of the ptr is a dict, the item has to be keyed
            if isinstance(value, dict):
                value[component.name] = model_value
                self._placements.append(([*path_parts, attribute_name, component.name], component))
            else:
                # Cant set value directly, since NoneType is a singleton.
                # Instead we use setattr using the pointer and attribute name.
                setattr(ptr, attribute_name, model_value)
                self._placements.append(([*path_parts, attribute_name], component))

        # Add and resolve references:
        for reference in self._references:
            # From pointer is always an attribute, to is a referenced object

            # insertion point
            insertion_path_parts = reference.from_ptr.split(".")
            insertion_attr = insertion_path_parts.pop()

            # referenced value
            value_path_parts = reference.to_ptr.split(".")
            value_attr = value_path_parts.pop()

            # pointer startpoint is the full config.
            ptr = config

            # Move pointer to the value
            for part in value_path_parts:
                if isinstance(ptr, dict):
                    ptr = ptr.get(part)
                else:
                    ptr = getattr(ptr, part)

            # Store pointer value, this will be inserted at insertion point
            try:
                pointer_value = ptr[value_attr]
            except KeyError:
                raise ValueError(
                    f"{reference.from_ptr} points at {reference.to_ptr}, which is not in the configuration: "
                    f"add the component it names"
                ) from None

            # Reset pointer to base of configuration
            ptr = config

            # Move pointer to insertion point
            for part in insertion_path_parts:
                if isinstance(ptr, dict):
                    ptr = ptr.get(part)
                else:
                    ptr = getattr(ptr, part)

            reference = Reference(pointer=reference.to_ptr)

            value = reference
            # Insert the referenced value dict to the insertion point.
            # If attribute of insertionpoint is a dict, value has to be keyed
            if isinstance(getattr(ptr, insertion_attr), dict):
                insertion_point = getattr(ptr, insertion_attr)
                insertion_point[pointer_value.name.value] = value
            else:
                # Otherwise, just set the source key as insertion point:
                setattr(ptr, insertion_attr, value)

        # Materialize augments onto target nodes' `augments` slot.
        # Targets are referenced by their tree path (e.g. "interfaces.Gi1/0/1");
        # the augment payload is keyed by the augment's type discriminator.
        for aug in self._augments:
            path_parts = aug._target_path.split(".")
            ptr = config
            for part in path_parts:
                if isinstance(ptr, dict):
                    ptr = ptr.get(part)
                else:
                    ptr = getattr(ptr, part)
                if ptr is None:
                    raise ValueError(
                        f"Augment '{aug.name}' targets '{aug._target_path}' "
                        f"which does not exist in the composed configuration"
                    )
            aug_key = aug.type if aug.name is None else f"{aug.type}__{aug.name}"
            ptr.augments[aug_key] = aug.model

        return config

    def origins(self) -> list[ComponentOrigin]:
        """The component behind each path of the tree as_model() last built, and where it was added."""
        origins = []
        for path, component in self._placements:
            config_map, file, line = self._sites.get(id(component), (None, None, None))
            origins.append(
                ComponentOrigin(
                    path=path,
                    component=type(component).__name__,
                    name=component.name,
                    config_map=config_map,
                    file=file,
                    line=line,
                )
            )
        return origins

    def _call_site(self) -> tuple[str | None, str | None, int | None]:
        """The config map and the file and line that called add(): the caller of add(), and the nearest
        ConfigMap above it on the stack."""
        caller = sys._getframe(2)
        frame, config_map = caller, None
        while frame is not None and config_map is None:
            owner = frame.f_locals.get("self")
            config_map = owner.name if isinstance(owner, ConfigMap) else None
            frame = frame.f_back
        return config_map, self._relative(caller.f_code.co_filename), caller.f_lineno

    def _relative(self, file: str) -> str:
        for root in self.source_roots:
            root = os.path.abspath(root)
            if os.path.abspath(file).startswith(root + os.sep):
                return os.path.relpath(file, root)
        return file

    def to_json(self):
        """
        Serialisera alla komponenter till rätt position i strukturen.
        """
        return self.as_model().model_dump()


Configuration.validate_component_mapping()
