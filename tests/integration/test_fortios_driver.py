"""What the FortiOS driver takes on, how it frames text for the mapper, and how it reads, masks and reaches a device."""

import asyncio
from types import SimpleNamespace

import pytest
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.exceptions import (
    AuthenticationFailed,
    ConnectionTimeout,
    DriverException,
    HostUnreachable,
    SshAlgorithmMismatch,
)
from acex_devkit.models.asset import Asset
from acex_devkit.models.codec_result import Span
from acex_devkit.models.composed_configuration import (
    ComposedConfiguration,
    LoggingComponents,
    Ntp,
    NtpServer,
    Snmp,
    SnmpAuthProtocol,
    SnmpCommunity,
    SnmpPrivProtocol,
    SnmpSecurityLevel,
    SnmpUser,
    System,
    SystemConfig,
)
from acex_devkit.models.credential import CredentialSecret
from acex_devkit.models.logging import RemoteServer, RemoteServers
from acex_devkit.models.platform import OS, Vendor
from acex_driver_fortinet_fortios_cli import framing
from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec
from acex_driver_fortinet_fortios_cli.driver import FortinetFortiOSCLIDriver
from acex_driver_fortinet_fortios_cli.normalizer import FortinetFortiOSNormalizer
from acex_driver_fortinet_fortios_cli.state import FortinetFortiOSState
from acex_driver_fortinet_fortios_cli.transport import transport as fortios
from asyncssh import KeyExchangeFailed, PermissionDenied

LOGIN = CredentialSecret(id=1, credential_type="userpass", fields={"username": "admin", "password": "pw"})

SHOW_FULL_CONFIGURATION = """\
#config-version=FGVM64-7.4.2-FW-build2571-230918:opmode=0:vdom=0:user=admin
#conf_file_ver=3139552461271467
#buildno=2571
#global_vdom=1
config system global
    set admintimeout 30
    set hostname "FGT-1"
    set timezone 26
end
config system dhcp server
    edit 1
        set status enable
        set netmask 255.255.255.0
        config ip-range
            set start-ip 192.168.1.10
        end
    next
    edit 2
        set status enable
    next
end
"""

# The same configuration as the mapper holds it: one space a level and no closing lines.
MAPPER_TEXT = """\
config system dhcp server
 edit 1
  set status enable
  config ip-range
   set start-ip 192.168.1.10
 edit 2
  set status enable
config system global
 set hostname "FGT-1"
"""

FORTIOS_TEXT = """\
config system dhcp server
    edit 1
        set status enable
        config ip-range
            set start-ip 192.168.1.10
        end
    next
    edit 2
        set status enable
    next
end
config system global
    set hostname "FGT-1"
end
"""


def fortinet_asset(os: OS) -> Asset:
    return Asset(vendor=Vendor.fortinet, serial_number="FGVM01", os=os, hardware_model="FortiGate-VM64-KVM")


def test_the_driver_takes_fortios_assets_only():
    driver = FortinetFortiOSCLIDriver()

    assert driver.supports(fortinet_asset(OS.fortinet_fortios))
    assert not driver.supports(
        Asset(vendor=Vendor.cisco, serial_number="FOC1", os=OS.cisco_iosxe, hardware_model="C9300-24P")
    )


def test_the_driver_lists_what_it_does_for_a_fortigate():
    capabilities = FortinetFortiOSCLIDriver().capabilities

    assert {(p.vendor, p.os) for p in capabilities.platforms} == {(Vendor.fortinet, OS.fortinet_fortios)}
    assert set(capabilities.operations) == {"get_config", "apply", "execute"}
    assert capabilities.configuration == [
        "interfaces",
        "routing_policy",
        "system.config",
        "system.logging.config.augments",
        "system.logging.remote_servers.servers",
        "system.ntp",
        "system.snmp",
    ]


def test_closing_lines_and_four_space_indents_are_added_to_the_mappers_text():
    assert framing.insert(MAPPER_TEXT).text == FORTIOS_TEXT


def test_closing_lines_and_four_space_indents_are_taken_from_fortios_text():
    assert framing.remove(FORTIOS_TEXT).text == MAPPER_TEXT


def test_text_that_has_been_through_both_directions_is_unchanged():
    without_header = SHOW_FULL_CONFIGURATION.split("\n", 4)[4]

    assert framing.insert(framing.remove(without_header).text).text == without_header


def test_a_span_takes_in_the_closing_lines_of_what_it_holds():
    layout = framing.insert(MAPPER_TEXT)
    servers = Span(start=1, end=7, path=["dhcp", "servers"])
    first = Span(start=2, end=5, path=["dhcp", "servers", "1"])
    range_ = Span(start=4, end=5, path=["dhcp", "servers", "1", "ip_range"])
    hostname = Span(start=9, end=9, path=["system", "config", "hostname"])

    # Lines of the FortiOS text: 1 config, 2 edit 1, 3 set status, 4 config ip-range, 5 set, 6 end, 7 next, 8 edit 2,
    # 9 set status, 10 next, 11 end, 12 config system global, 13 set hostname, 14 end.
    assert layout.span(servers) == Span(start=1, end=11, path=["dhcp", "servers"])
    assert layout.span(first) == Span(start=2, end=7, path=["dhcp", "servers", "1"])
    assert layout.span(range_) == Span(start=4, end=6, path=["dhcp", "servers", "1", "ip_range"])
    assert layout.span(hostname) == Span(start=13, end=13, path=["system", "config", "hostname"])


def test_a_span_read_from_fortios_text_points_at_the_same_lines_when_the_text_is_framed_again():
    layout = framing.remove(FORTIOS_TEXT)

    first = Span(start=2, end=5, path=["dhcp", "servers", "1"])

    assert layout.span(first) == Span(start=2, end=7, path=["dhcp", "servers", "1"])


def test_the_hostname_is_written_the_way_fortios_writes_it():
    config = ComposedConfiguration(system=System(config=SystemConfig(hostname="FGT-1")))

    result = FortinetFortiOSCodec().render(config, None)

    assert result.payload == 'config system global\n    set hostname "FGT-1"\nend'
    assert result.metadata.spans == [
        Span(start=1, end=3, path=["system", "config"]),
        Span(start=2, end=2, path=["system", "config", "hostname"]),
    ]


def test_the_hostname_is_read_from_show_full_configuration():
    result = FortinetFortiOSCodec().parse(SHOW_FULL_CONFIGURATION, None)

    assert result.configuration.system.config.hostname.value == "FGT-1"
    assert result.metadata.spans == [Span(start=1, end=5, path=["system", "config"])]


def test_what_is_written_reads_back_the_same():
    config = ComposedConfiguration(system=System(config=SystemConfig(hostname="FGT-1")))
    codec = FortinetFortiOSCodec()

    read = codec.parse(codec.render(config, None).payload, None).configuration

    assert read.system.config.hostname.value == "FGT-1"
    assert ConfigDiffer().diff(desired_config=config, observed_config=read).get_all_changes() == []


def test_lines_the_syntax_has_no_field_for_are_unmatched_with_the_indent_the_device_wrote():
    result = FortinetFortiOSCodec().parse(SHOW_FULL_CONFIGURATION, None)

    unmatched = [(entry.line, entry.parents) for entry in result.metadata.unmatched]

    assert ("    set admintimeout 30", ["config system global"]) in unmatched
    assert (
        "            set start-ip 192.168.1.10",
        ["config system dhcp server", "    edit 1", "        config ip-range"],
    ) in unmatched
    assert not any(line.strip() in framing.CLOSERS for line, _ in unmatched)


def _patch(desired: ComposedConfiguration, observed: str = SHOW_FULL_CONFIGURATION, prune: bool = False):
    """The patch from a configuration read from a device to `desired`, as a patch job makes it."""
    codec = FortinetFortiOSCodec()
    read = codec.parse(observed, None).configuration if observed else ComposedConfiguration()
    diff = ConfigDiffer().diff(desired_config=desired, observed_config=read)
    return codec.render_patch(diff.scoped([], prune), None)


def _system(**settings) -> ComposedConfiguration:
    return ComposedConfiguration(system=System(config=SystemConfig(**settings)))


def test_a_changed_hostname_is_patched_as_fortios_writes_it():
    result = _patch(_system(hostname="FGT-2"))

    assert result.payload == 'config system global\n    set hostname "FGT-2"\nend'
    assert result.metadata.unrendered == []
    assert FortinetFortiOSCodec().parse(result.payload, None).configuration.system.config.hostname.value == "FGT-2"


def test_a_device_that_already_matches_gets_an_empty_patch():
    result = _patch(_system(hostname="FGT-1"))

    assert (result.payload, result.metadata.unrendered) == ("", [])


def test_a_hostname_that_is_not_declared_is_never_removed():
    pruned = _patch(ComposedConfiguration(), prune=True)

    # `unset hostname` would give the unit its model name back, which reads as a hostname again.
    assert (pruned.payload, pruned.metadata.unrendered) == ("", [["system", "config"]])
    assert _patch(ComposedConfiguration()).payload == ""


def test_with_prune_the_hostname_is_kept_when_only_another_setting_is_declared():
    result = _patch(_system(domain_name="example.com"), prune=True)

    assert (result.payload, result.metadata.unrendered) == ("", [["system", "config"]])


@pytest.mark.parametrize("observed", [SHOW_FULL_CONFIGURATION, ""], ids=["changed", "added"])
def test_a_setting_fortios_has_no_line_for_is_unrendered_and_nothing_is_sent_for_it(observed):
    hostname = {"hostname": "FGT-1"} if observed else {}

    result = _patch(_system(domain_name="example.com", **hostname), observed)

    assert result.payload == ""
    assert result.metadata.unrendered == [["system", "config"]]


def test_the_hostname_is_patched_beside_a_setting_fortios_has_no_line_for():
    result = _patch(_system(hostname="FGT-2", domain_name="example.com"))

    assert result.payload == 'config system global\n    set hostname "FGT-2"\nend'
    assert result.metadata.unrendered == []


# The settings of an NTP client, syslog, SNMP and the system's contact and location, as `show full-configuration`
# prints them and after masking.
SERVICES = """\
config system global
    set hostname "FGT-1"
end
config system snmp sysinfo
    set status enable
    set description ''
    set contact-info "noc@example.com"
    set location "Rack \\"A\\", O\\'Brien \\\\ 2"
end
config system snmp community
    edit 1
        set name "<REDACTED>"
        set status enable
        config hosts
            edit 1
                set ip 10.1.1.9 255.255.255.255
            next
        end
    next
end
config system ntp
    set ntpsync enable
    set type custom
    set syncinterval 60
    config ntpserver
        edit 1
            set server "10.1.1.1"
            set ntpv3 disable
        next
        edit 4
            set server "ntp.example.com"
            set ntpv3 enable
        next
    end
    set source-ip 0.0.0.0
end
config log syslogd setting
    set status disable
end
config log syslogd2 setting
    set status enable
    set server "10.1.1.2"
    set mode reliable
    set port 514
    set facility local7
    set source-ip ''
end
config log syslogd3 setting
    set status enable
    set server "10.1.1.3"
    set mode udp
    set port 1514
    set source-ip "10.1.1.254"
end
config log syslogd4 setting
    set status disable
end
"""

# A FortiGate that takes its time from FortiGuard and has nothing else set.
UNCONFIGURED = """\
config system global
    set hostname "FGT-1"
end
config system snmp sysinfo
    set status disable
    set contact-info ''
    set location ''
end
config system ntp
    set ntpsync enable
    set type fortiguard
end
config log syslogd setting
    set status disable
end
"""


def declared(**parts) -> ComposedConfiguration:
    """A desired configuration from plain values, its entries keyed by made-up component names."""
    system: dict = {}
    if "settings" in parts:
        system["config"] = SystemConfig(**parts["settings"])
    if "ntp" in parts:
        servers = {f"ntp-{n}": NtpServer(**server) for n, server in enumerate(parts["ntp"])}
        system["ntp"] = Ntp(servers=servers)
    if "syslog" in parts:
        servers = {f"log-{n}": RemoteServer(name=f"log-{n}", **server) for n, server in enumerate(parts["syslog"])}
        system["logging"] = LoggingComponents(remote_servers=RemoteServers(servers=servers))
    if "communities" in parts or "users" in parts:
        communities = {name: SnmpCommunity(name=name, community=name) for name in parts.get("communities", [])}
        users = {user["username"]: SnmpUser(**user) for user in parts.get("users", [])}
        system["snmp"] = Snmp(communities=communities, users=users)
    return ComposedConfiguration(system=System(**system))


def test_the_settings_of_a_fortigates_services_are_read():
    result = FortinetFortiOSCodec().parse(SERVICES, None)
    system = result.configuration.system

    assert system.config.contact.value == "noc@example.com"
    assert system.config.location.value == 'Rack "A", O\'Brien \\ 2'
    assert {key: (s.address.value, s.version.value) for key, s in system.ntp.servers.items()} == {
        "1": ("10.1.1.1", 4),
        "4": ("ntp.example.com", 3),
    }
    # A disabled syslog setting holds no server.
    servers = system.logging.remote_servers.servers
    assert {key: (s.host.value, s.transport.value, s.port.value) for key, s in servers.items()} == {
        "syslogd2": ("10.1.1.2", "tcp", 514),
        "syslogd3": ("10.1.1.3", "udp", 1514),
    }
    assert (servers["syslogd2"].source_address, servers["syslogd3"].source_address.value) == (None, "10.1.1.254")
    assert {key: c.community.value for key, c in system.snmp.communities.items()} == {"1": "<REDACTED>"}
    paths = [span.path for span in result.metadata.spans]
    assert ["system", "logging", "remote_servers", "servers", "syslogd"] not in paths


def test_empty_strings_and_disabled_settings_read_as_nothing():
    system = FortinetFortiOSCodec().parse(UNCONFIGURED, None).configuration.system

    assert (system.config.contact, system.config.location) == (None, None)
    assert system.logging.remote_servers.servers == {}
    assert system.ntp.servers == {}


def test_the_services_render_and_read_back_the_same():
    config = declared(
        settings={"hostname": "FGT-1", "contact": "noc", "location": 'Rack "A", O\'Brien \\ 2'},
        ntp=[{"address": "10.1.1.1", "version": 4}, {"address": "ntp.example.com"}],
        syslog=[{"host": "10.1.1.2", "transport": "tcp"}, {"host": "10.1.1.3", "port": 514}],
        communities=["public"],
    )
    codec = FortinetFortiOSCodec()

    rendered = codec.render(config, None).payload
    read = codec.parse(rendered, None).configuration

    assert "config log syslogd setting\n" in rendered and "config log syslogd2 setting\n" in rendered
    assert ConfigDiffer().diff(desired_config=config, observed_config=read).added == []
    assert ConfigDiffer().diff(desired_config=config, observed_config=read).changed == []


def test_a_value_that_would_break_the_line_is_not_sent():
    result = _patch(declared(settings={"contact": "one\ntwo"}), UNCONFIGURED)

    assert (result.payload, result.metadata.unrendered) == ("", [["system", "config"]])


def test_contact_and_location_are_written_with_quotes_escaped():
    result = _patch(declared(settings={"contact": "noc", "location": 'Rack "A"'}), UNCONFIGURED)

    assert result.payload == (
        'config system snmp sysinfo\n    set contact-info "noc"\n    set location "Rack \\"A\\""\nend'
    )
    assert result.metadata.unrendered == []


def test_a_hostname_and_a_contact_are_each_written_where_fortios_keeps_them():
    result = _patch(declared(settings={"hostname": "FGT-2", "contact": "noc"}), UNCONFIGURED)

    assert result.payload == (
        'config system global\n    set hostname "FGT-2"\nend\n'
        'config system snmp sysinfo\n    set contact-info "noc"\nend'
    )


def test_new_ntp_servers_are_numbered_by_the_fortigate_and_switch_it_to_custom_servers():
    result = _patch(declared(ntp=[{"address": "10.1.1.1"}, {"address": "10.1.1.2", "version": 3}]), UNCONFIGURED)

    assert result.payload.splitlines() == [
        "config system ntp",
        "    set type custom",
        "    config ntpserver",
        "        edit 0",
        '            set server "10.1.1.1"',
        "        next",
        "        edit 0",
        '            set server "10.1.1.2"',
        "            set ntpv3 enable",
        "        next",
        "    end",
        "end",
    ]


def test_a_changed_ntp_server_is_written_under_the_number_it_has_on_the_fortigate():
    result = _patch(declared(ntp=[{"address": "ntp.example.com", "version": 4}]), SERVICES)

    assert result.payload == (
        "config system ntp\n    config ntpserver\n        edit 4\n            set ntpv3 disable\n"
        "        next\n    end\nend"
    )


def test_with_prune_an_ntp_server_that_is_not_declared_is_deleted_after_the_new_one_is_there():
    result = _patch(declared(ntp=[{"address": "10.9.9.9"}]), SERVICES, prune=True)

    ntp = result.payload.split("config system ntp\n")[1].split("\nconfig log")[0]
    assert ntp.index('set server "10.9.9.9"') < ntp.index("delete 1") < ntp.index("delete 4")


def test_the_last_custom_ntp_server_is_not_deleted():
    # FortiOS refuses it while custom servers are what it uses.
    result = _patch(declared(), SERVICES, prune=True)

    assert "delete" not in result.payload
    assert ["system", "ntp", "servers", "1"] in result.metadata.unrendered


def test_a_new_syslog_server_takes_a_free_setting_and_the_defaults_it_does_not_declare():
    result = _patch(declared(syslog=[{"host": "10.1.1.4"}, {"host": "10.1.1.5", "transport": "tcp"}]), SERVICES)

    # syslogd2 and syslogd3 are taken.
    assert result.payload.splitlines() == [
        "config log syslogd setting",
        "    set status enable",
        '    set server "10.1.1.4"',
        "    set port 514",
        "    set mode udp",
        "    unset source-ip",
        "end",
        "config log syslogd4 setting",
        "    set status enable",
        '    set server "10.1.1.5"',
        "    set port 514",
        "    set mode reliable",
        "    unset source-ip",
        "end",
    ]


def test_a_changed_syslog_server_is_written_to_the_setting_that_holds_it():
    result = _patch(declared(syslog=[{"host": "10.1.1.2", "transport": "udp"}]), SERVICES)

    assert result.payload == "config log syslogd2 setting\n    set mode udp\nend"


@pytest.mark.parametrize(
    "server",
    [
        {"host": "10.1.1.4", "port": 1514},
        # The setting has port 1514: FortiOS would ask to confirm any change to it, and put 514 back.
        {"host": "10.1.1.3", "transport": "tcp"},
    ],
    ids=["new", "changed"],
)
def test_a_syslog_server_on_another_port_than_514_is_not_written(server):
    result = _patch(declared(syslog=[server]), SERVICES)

    assert result.payload == ""
    assert len(result.metadata.unrendered) == 1


def test_a_syslog_server_can_be_moved_to_port_514():
    result = _patch(declared(syslog=[{"host": "10.1.1.3", "port": 514}]), SERVICES)

    assert result.payload == "config log syslogd3 setting\n    set port 514\nend"


def test_with_prune_a_syslog_server_that_is_not_declared_is_disabled():
    result = _patch(declared(syslog=[{"host": "10.1.1.2"}]), SERVICES, prune=True)

    assert "config log syslogd3 setting\n    set status disable\nend" in result.payload
    assert "syslogd2" not in result.payload


def test_an_snmp_community_is_added_when_the_fortigate_has_none():
    result = _patch(declared(communities=["s3cret"]), UNCONFIGURED)

    assert result.payload == ('config system snmp community\n    edit 0\n        set name "s3cret"\n    next\nend')


def test_a_masked_community_stands_for_the_declared_one_and_is_never_deleted():
    assert _patch(declared(communities=["s3cret"]), SERVICES).payload == ""

    pruned = _patch(declared(), SERVICES, prune=True)

    assert "snmp" not in pruned.payload
    assert ["system", "snmp", "communities", "1"] in pruned.metadata.unrendered


SNMP_USERS = """\
config system snmp user
    edit "monitor"
        set status enable
        set notify-hosts 10.1.1.9
        set security-level auth-priv
        set auth-proto sha
        set auth-pwd ENC <REDACTED>
        set priv-proto aes
        set priv-pwd ENC <REDACTED>
    next
    edit "readonly"
        set security-level no-auth-no-priv
    next
end
"""


def snmp_user(username="monitor", **fields) -> dict:
    return {"username": username, "security_level": SnmpSecurityLevel.AUTH_PRIV, **fields}


def test_the_snmp_users_of_a_fortigate_are_read_with_their_passwords_masked():
    result = FortinetFortiOSCodec().parse(SNMP_USERS, None)
    users = result.configuration.system.snmp.users

    assert {
        name: (u.security_level.value, Tree.value(u, "auth_protocol"), Tree.value(u, "priv_protocol"))
        for name, u in users.items()
    } == {
        "monitor": (SnmpSecurityLevel.AUTH_PRIV, SnmpAuthProtocol.SHA1, SnmpPrivProtocol.AES128),
        "readonly": (SnmpSecurityLevel.NO_AUTH_NO_PRIV, None, None),
    }
    assert users["monitor"].auth_password.value == "<REDACTED>"
    assert [line.line.strip() for line in result.metadata.unmatched] == [
        "set status enable",
        "set notify-hosts 10.1.1.9",
    ]


def test_an_snmp_user_is_written_with_its_passwords_quoted_and_read_back_the_same():
    config = declared(
        users=[
            snmp_user(
                auth_protocol=SnmpAuthProtocol.SHA256,
                auth_password='Pw "1" \\ x',
                priv_protocol=SnmpPrivProtocol.AES256,
                priv_password="Priv-pw-2",
            )
        ]
    )
    codec = FortinetFortiOSCodec()

    rendered = codec.render(config, None).payload
    read = codec.parse(rendered, None).configuration
    diff = ConfigDiffer().diff(desired_config=config, observed_config=read)

    assert 'set auth-pwd "Pw \\"1\\" \\\\ x"' in rendered
    assert "set priv-proto aes256\n" in rendered
    assert (diff.added, diff.changed, diff.removed) == ([], [], [])


def test_a_new_snmp_user_is_added_in_the_order_fortios_needs_its_settings():
    config = declared(
        users=[
            snmp_user(
                auth_protocol=SnmpAuthProtocol.SHA1,
                auth_password="Auth-pw-1",
                priv_protocol=SnmpPrivProtocol.AES128,
                priv_password="Priv-pw-2",
            )
        ]
    )

    assert _patch(config, UNCONFIGURED).payload == (
        "config system snmp user\n"
        '    edit "monitor"\n'
        "        set security-level auth-priv\n"
        "        set auth-proto sha\n"
        '        set auth-pwd "Auth-pw-1"\n'
        "        set priv-proto aes\n"
        '        set priv-pwd "Priv-pw-2"\n'
        "    next\n"
        "end"
    )


def test_an_snmp_user_the_fortigate_already_has_is_not_written_again():
    config = declared(users=[snmp_user(auth_password="Auth-pw-1", priv_password="Priv-pw-2")])

    assert _patch(config, SNMP_USERS).payload == ""


def test_only_the_setting_that_differs_is_written_for_an_snmp_user():
    config = declared(users=[snmp_user(auth_protocol=SnmpAuthProtocol.SHA256)])

    assert _patch(config, SNMP_USERS).payload == (
        'config system snmp user\n    edit "monitor"\n        set auth-proto sha256\n    next\nend'
    )


def test_with_prune_an_snmp_user_that_is_not_declared_is_deleted():
    result = _patch(declared(users=[snmp_user()]), SNMP_USERS, prune=True)

    assert result.payload == 'config system snmp user\n    delete "readonly"\nend'


@pytest.mark.parametrize(
    "unwritable",
    [{"priv_protocol": SnmpPrivProtocol.TRIPLE_DES}, {"auth_password": "one\ntwo"}],
    ids=["a protocol FortiOS does not have", "a password that would break the line"],
)
def test_an_snmp_user_that_would_be_written_without_something_it_declares_is_not_written(unwritable):
    result = _patch(declared(users=[snmp_user("new", **unwritable)]), UNCONFIGURED)

    assert result.payload == ""
    assert ["system", "snmp", "users", "new"] in result.metadata.unrendered


def test_the_header_the_device_writes_ahead_of_the_configuration_is_dropped():
    normalized = FortinetFortiOSCodec().normalize(SHOW_FULL_CONFIGURATION)

    assert normalized.startswith("config system global\n")
    assert "#" not in normalized


MASKED = """\
config system admin
    edit "admin"
        set password ENC <REDACTED>
    next
end
config user radius
    edit "radius1"
        set secret <REDACTED>
        set server "10.1.1.9"
    next
end
config vpn certificate local
    edit "Fortinet_Factory"
        set private-key "<REDACTED>"
        set comments "kept"
    next
end
"""

UNMASKED = """\
config system admin
    edit "admin"
        set password ENC SH2abcdefghijklmnopqrstuvwxyz==
    next
end
config user radius
    edit "radius1"
        set secret mysecret
        set server "10.1.1.9"
    next
end
config vpn certificate local
    edit "Fortinet_Factory"
        set private-key "-----BEGIN ENCRYPTED PRIVATE KEY-----
MIIFDjBABgkqhkiG9w0BBQ0wMzAbBgkqhkiG9w0BBQwwDgQIabc
-----END ENCRYPTED PRIVATE KEY-----"
        set comments "kept"
    next
end
"""


def test_secrets_are_masked_and_the_rest_of_the_line_and_the_configuration_are_kept():
    assert FortinetFortiOSCodec().mask(UNMASKED) == MASKED


# `set name` is a secret only where it names an SNMP community, so every other name has to survive.
COMMUNITIES = """\
config system snmp community
    edit 1
        set name "{secret}"
        config hosts
            edit 1
                set ip 10.1.1.9 255.255.255.255
            next
        end
    next
    edit 2
        set name "{secret}"
    next
end
config switch-controller snmp-community
    edit 1
        set name "{secret}"
    next
end
config wireless-controller snmp
    config community
        edit 1
            set name "{secret}"
        next
    end
end
config switch-controller managed-switch
    edit "S124EN0000000001"
        config snmp-community
            edit 1
                set name "{secret}"
            next
        end
        set name "access-switch"
    next
end
config system replacemsg-group
    edit 1
        set name "kept"
    next
end
"""


def test_snmp_community_strings_are_masked_and_no_other_name():
    masked = FortinetFortiOSCodec().mask(COMMUNITIES.format(secret="s3cret community"))

    assert masked == COMMUNITIES.format(secret="<REDACTED>")
    assert FortinetFortiOSCodec().mask(masked) == masked


def test_masking_twice_changes_nothing():
    once = FortinetFortiOSCodec().mask(UNMASKED)

    assert FortinetFortiOSCodec().mask(once) == once


def test_a_configuration_without_secrets_is_not_changed_by_masking():
    clean = framing.insert(MAPPER_TEXT).text

    assert FortinetFortiOSNormalizer().mask(clean).config == clean


@pytest.mark.parametrize(
    "name",
    [
        "passwd1",
        "auth-password-l1",
        "inter-controller-key",
        "ppk-secret",
        "proxy-password",
        "sim1-pin",
        "a-setting-the-driver-has-never-heard-of",
    ],
)
def test_a_value_the_device_keeps_encrypted_is_masked_whatever_the_setting_is_called(name):
    text = f"config system x\n    set {name} ENC SH2abcdefghijklmnopqrstuvwxyz==\nend\n"

    assert FortinetFortiOSCodec().mask(text) == f"config system x\n    set {name} ENC <REDACTED>\nend\n"


def test_two_reads_of_a_device_that_has_not_changed_mask_to_the_same_configuration():
    first = 'config system x\n    set sim1-pin ENC SH2aaaaaaaaaaaaaaaaaaaaaaaaaa==\n    set hostname "a"\nend\n'
    second = first.replace("aaaaaaaaaaaaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbbbbbbbbbbbb")

    assert first != second
    assert FortinetFortiOSCodec().mask(first) == FortinetFortiOSCodec().mask(second)


def test_a_setting_that_only_mentions_enc_is_not_masked():
    text = 'config system x\n    set description "ENC is a word here"\n    set mode ENC\nend\n'

    assert FortinetFortiOSCodec().mask(text) == text


GET_SYSTEM_STATUS = """\
Version: FortiGate-VM64-KVM v7.4.2,build2571,230918 (GA.F)
Virus-DB: 92.08647(2023-09-18 00:08)
Serial-Number: FGVMEVABCDEF1234
BIOS version: 04000002
Hostname: FGT-1
Operation Mode: NAT
"""


def test_the_facts_are_read_from_get_system_status():
    async def execute(commands):
        assert commands == ["get system status"]
        return [GET_SYSTEM_STATUS]

    facts = asyncio.run(FortinetFortiOSState().get_facts(SimpleNamespace(execute=execute)))

    assert (facts.vendor, facts.os) == (Vendor.fortinet, OS.fortinet_fortios)
    assert facts.os_version == "7.4.2"
    assert facts.hardware_model == "FortiGate-VM64-KVM"
    assert facts.serial_number == "FGVMEVABCDEF1234"


def open_failing_with(monkeypatch, error):
    async def connect(*args, **kwargs):
        raise error

    monkeypatch.setattr(fortios.asyncssh, "connect", connect)
    asyncio.run(fortios.FortinetFortiOSTransport("10.0.0.1", [LOGIN]).open())


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (PermissionDenied("Permission denied"), AuthenticationFailed),
        (KeyExchangeFailed("No matching key exchange algorithm found"), SshAlgorithmMismatch),
        (TimeoutError("timed out"), ConnectionTimeout),
        (ConnectionRefusedError(61, "Connect call failed"), HostUnreachable),
        (OSError(113, "No route to host"), HostUnreachable),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else value.__name__,
)
def test_an_error_while_opening_is_raised_as_the_devkit_error_for_it(monkeypatch, error, raised):
    with pytest.raises(raised) as caught:
        open_failing_with(monkeypatch, error)

    assert type(caught.value) is raised


class FakeConnection:
    """What `asyncssh.connect` returns for a configuration: a script typed into a session is answered by `answers`,
    keyed by the command (None for a session)."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.runs = []

    async def run(self, command, input=None, check=True):
        self.runs.append((command, input))
        return SimpleNamespace(stdout=self.answers.get(command, ""))


class FakeFortiOS:
    """What `asyncssh.connect` returns for a unit that is read: each `create_process` is a CLI session that prints a
    prompt and takes a command line. The output is printed `page` lines at a time; after each page but the last the
    pager prints `--More--` and waits for a key, which it echoes and erases the way FortiOS does. `exit` ends the
    session. With `pager=False` the output is printed at once.

    A session with a terminal echoes what is typed, wrapped at 80 columns with a space and a backspace, and ends its
    lines with a carriage return. With `ends_early_without_a_terminal=n`, a session without one goes back to the
    prompt after n pages."""

    def __init__(
        self,
        outputs,
        page=3,
        name="FGT-1",
        sign="#",
        pager=True,
        cut_after=None,
        keys_taken=True,
        split_after=None,
        ends_early_without_a_terminal=None,
    ):
        self.outputs = outputs
        self.page = page
        self.name = name
        self.sign = sign
        self.pager = pager
        self.cut_after = cut_after
        self.keys_taken = keys_taken
        self.split_after = split_after
        self.ends_early_without_a_terminal = ends_early_without_a_terminal
        self.sessions = []

    async def create_process(self, **kwargs):
        session = FakeSession(self, terminal=bool(kwargs.get("term_type")))
        self.sessions.append(session)
        return session


class FakeSession:
    def __init__(self, device, terminal):
        self.device = device
        self.terminal = terminal
        self.typed = []
        self.writes = []
        self.keys = 0
        self.closed = False
        self.stdin = self
        self.stdout = self
        self._out = asyncio.Queue()
        self._in = bytearray()
        self._wake = asyncio.Event()
        self._task = asyncio.ensure_future(self._serve())

    # stdin
    def write(self, data):
        self.writes.append(data)
        self._in.extend(data)
        self._wake.set()

    # stdout
    async def read(self, n):
        return await self._out.get()

    def close(self):
        self.closed = True
        self._task.cancel()

    @property
    def lines(self):
        """What was typed, line by line, without the keys left over in front of a line."""
        return [line.strip() for line in b"".join(self.writes).decode().split("\n") if line.strip()]

    def _say(self, text):
        if text:
            self._out.put_nowait((text.replace("\n", "\r\n") if self.terminal else text).encode())

    def _echo(self, typed, column):
        """What a terminal shows of `typed`, printed from `column` on."""
        shown = "".join(c + (" \x08" if (column + i + 1) % 80 == 0 else "") for i, c in enumerate(typed))
        self._say(shown)

    async def _byte(self):
        while not self._in:
            self._wake.clear()
            await self._wake.wait()
        return self._in.pop(0)

    async def _line(self):
        line = bytearray()
        while True:
            byte = await self._byte()
            if byte == ord("\n"):
                return line.decode().strip()
            line.append(byte)

    async def _serve(self):
        d = self.device
        prompt = f"{d.name} {d.sign} "
        self._say(prompt)
        while True:
            command = await self._line()
            self.typed.append(command)
            if self.terminal:
                self._echo(command, len(prompt))
                self._say("\r\n")
            if command == "exit":
                self._out.put_nowait(b"")
                return
            lines = d.outputs.get(command, "Unknown action 0\n").splitlines(keepends=True)
            step = d.page if d.pager else max(len(lines), 1)
            pages = [lines[i : i + step] for i in range(0, len(lines), step)] or [[]]
            for number, page in enumerate(pages):
                text = "".join(page)
                if d.split_after and d.split_after in text:
                    head, _, rest = text.partition(d.split_after)
                    self._say(head + d.split_after)
                    await asyncio.sleep(0.02)
                    text = rest
                self._say(text)
                if not self.terminal and number + 1 == d.ends_early_without_a_terminal:
                    break
                if number < len(pages) - 1:
                    self._say("--More-- ")
                    if d.cut_after == number:
                        self._out.put_nowait(b"")
                        return
                    if d.keys_taken:
                        await self._byte()
                        self.keys += 1
                        self._say(" \r         \r")
                    else:
                        await asyncio.sleep(3600)
            self._say(prompt)
            if self.terminal:
                # The keys no page took are still waiting, and are typed at this prompt.
                left = len(self._in) - len(self._in.lstrip(b" "))
                del self._in[:left]
                self._echo(" " * left, len(prompt))


def transport_on(connection):
    transport = fortios.FortinetFortiOSTransport("10.0.0.1", [LOGIN])
    transport.conn = connection
    return transport


LONG_CONFIGURATION = "".join(
    [SHOW_FULL_CONFIGURATION.split("config system global")[0]]
    + [
        f'config firewall address\n    edit "host-{n}"\n        set subnet 10.0.{n // 250}.{n % 250} 255.255.255.255\n'
        "    next\nend\n"
        for n in range(300)
    ]
    + ['config system global\n    set hostname "FGT-1"\nend\n']
)


def test_a_configuration_is_read_with_the_pager_answered_and_nothing_changed_in_the_device():
    unit = FakeFortiOS({"show full-configuration": SHOW_FULL_CONFIGURATION}, page=4)

    config = asyncio.run(transport_on(unit).get_config())

    assert config == SHOW_FULL_CONFIGURATION
    assert [s.lines for s in unit.sessions] == [["show full-configuration", "exit"]]
    assert unit.sessions[0].keys == len(SHOW_FULL_CONFIGURATION.splitlines()) // 4


def test_a_long_configuration_is_read_whole_and_the_keys_for_its_pages_are_sent_in_batches():
    unit = FakeFortiOS({"show full-configuration": LONG_CONFIGURATION}, page=7)

    config = asyncio.run(transport_on(unit).get_config())

    pages = len(LONG_CONFIGURATION.splitlines()) // 7
    assert config == LONG_CONFIGURATION
    assert unit.sessions[0].keys == pages
    assert len(unit.sessions[0].writes) < pages // 4


def test_a_unit_that_ends_the_output_early_without_a_terminal_is_read_whole():
    unit = FakeFortiOS({"show full-configuration": LONG_CONFIGURATION}, page=7, ends_early_without_a_terminal=40)

    assert asyncio.run(transport_on(unit).get_config()) == LONG_CONFIGURATION


@pytest.mark.parametrize("keys", [32, 200], ids=["on-the-prompt-line", "wrapped"])
def test_the_keys_left_over_and_echoed_after_the_last_prompt_do_not_hide_it(monkeypatch, keys):
    unit = FakeFortiOS({"show full-configuration": SHOW_FULL_CONFIGURATION}, page=4)
    transport = transport_on(unit)
    monkeypatch.setattr(fortios, "PAGE_KEYS", b" " * keys)
    monkeypatch.setattr(transport, "CONFIG_TIMEOUT", 5)

    assert asyncio.run(transport.get_config()) == SHOW_FULL_CONFIGURATION


def test_the_echo_of_a_command_wider_than_the_terminal_is_not_part_of_its_output():
    command = "get system status | grep -i " + "x" * 100
    unit = FakeFortiOS({command: "Version: x\n"})

    assert asyncio.run(transport_on(unit).execute([command])) == ["Version: x\n"]


def test_a_command_that_fits_on_one_page_is_not_given_a_key():
    unit = FakeFortiOS(
        {"get system status": "Version: FortiGate-VM64 v7.4.2,build2571\nSerial-Number: FGVM01\n"}, page=40
    )

    assert asyncio.run(transport_on(unit).execute(["get system status"])) == [
        "Version: FortiGate-VM64 v7.4.2,build2571\nSerial-Number: FGVM01\n"
    ]
    assert unit.sessions[0].keys == 0


def test_the_commands_of_a_request_are_typed_into_one_session_and_answer_in_order():
    unit = FakeFortiOS({"get system status": "status\n", "get system performance status": "perf\n"})

    answers = asyncio.run(transport_on(unit).execute(["get system status", "get system performance status"]))

    assert answers == ["status\n", "perf\n"]
    assert [s.lines for s in unit.sessions] == [["get system status", "get system performance status", "exit"]]


def test_the_ping_options_set_in_a_request_are_in_force_for_the_ping_after_them():
    commands = ["execute ping-options df-bit yes", "execute ping-options data-size 5000", "execute ping 192.0.2.1"]
    unit = FakeFortiOS({commands[0]: "", commands[1]: "", commands[2]: "PING 192.0.2.1: 5000 data bytes\n"})

    answers = asyncio.run(transport_on(unit).execute(commands))

    assert answers == ["\n", "\n", "PING 192.0.2.1: 5000 data bytes\n"]
    assert len(unit.sessions) == 1


def test_a_command_after_one_that_took_pages_is_answered_whole(monkeypatch):
    unit = FakeFortiOS({"show system interface": LONG_CONFIGURATION, "get system status": "status\n"}, page=7)
    transport = transport_on(unit)
    monkeypatch.setattr(fortios, "PAGE_KEYS", b" " * 4)

    answers = asyncio.run(transport.execute(["show system interface", "get system status"]))

    assert answers == [LONG_CONFIGURATION, "status\n"]
    assert len(unit.sessions) == 1


def test_a_request_without_commands_opens_no_session():
    unit = FakeFortiOS({})

    assert asyncio.run(transport_on(unit).execute([])) == []
    assert unit.sessions == []


@pytest.mark.parametrize(
    "prompt", ["FGT-1 # ", "FGT-1 (global) # ", "FGT-1 $ ", "FGT-1 (root) $ ", "FGT-1 $ " + " " * 32]
)
def test_a_line_that_ends_in_hash_or_dollar_is_a_prompt(prompt):
    assert fortios.PROMPT_LINE.match(prompt)


@pytest.mark.parametrize("line", ["set comments $", "price in $ ", "FGT-1 $ x", "FGT-1 #x"])
def test_a_line_that_is_not_a_prompt_is_not_taken_for_one(line):
    assert not fortios.PROMPT_LINE.match(line)


def test_an_administrator_whose_prompt_ends_in_dollar_reads_and_runs_commands():
    unit = FakeFortiOS(
        {"show full-configuration": SHOW_FULL_CONFIGURATION, "get system status": "status\n"}, page=4, sign="$"
    )
    transport = transport_on(unit)

    assert asyncio.run(transport.get_config()) == SHOW_FULL_CONFIGURATION
    assert asyncio.run(transport.execute(["get system status"])) == ["status\n"]


def test_a_line_in_the_output_that_looks_like_a_prompt_is_not_taken_for_the_end():
    output = SHOW_FULL_CONFIGURATION.replace(
        "end\nconfig system dhcp server", "end\nFGT-1 # \nconfig system dhcp server"
    )
    unit = FakeFortiOS({"show full-configuration": output}, pager=False, split_after="FGT-1 # ")

    assert asyncio.run(transport_on(unit).get_config()) == output


def test_a_session_that_ends_before_the_output_is_complete_is_an_error_that_carries_what_was_printed():
    unit = FakeFortiOS({"show full-configuration": SHOW_FULL_CONFIGURATION}, page=4, cut_after=1)

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(unit).get_config())

    assert "ended the session before the output was complete" in str(caught.value)
    assert "config-version" not in str(caught.value)


def test_a_pager_that_takes_no_keys_is_a_timeout(monkeypatch):
    unit = FakeFortiOS({"get system status": "a\nb\nc\nd\n"}, page=2, keys_taken=False)
    transport = transport_on(unit)
    monkeypatch.setattr(transport, "COMMAND_TIMEOUT", 0.3)
    monkeypatch.setattr(fortios, "STUCK", 0.05)

    with pytest.raises(ConnectionTimeout):
        asyncio.run(transport.execute(["get system status"]))

    assert len(unit.sessions[0].writes) > 1


def test_a_marker_of_the_pager_left_in_the_output_is_an_error():
    unit = FakeFortiOS({"get system status": "Version: x\n--More--\nSerial-Number: y\n"}, pager=False)

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(unit).execute(["get system status"]))

    assert "cut off by the pager" in str(caught.value)


def test_a_session_that_does_not_answer_is_a_connection_timeout(monkeypatch):
    class Silent:
        async def create_process(self, **kwargs):
            return SimpleNamespace(
                stdin=SimpleNamespace(write=lambda data: None),
                stdout=SimpleNamespace(read=lambda n: asyncio.sleep(10)),
                close=lambda: None,
            )

    transport = transport_on(Silent())
    monkeypatch.setattr(transport, "COMMAND_TIMEOUT", 0.01)

    with pytest.raises(ConnectionTimeout):
        asyncio.run(transport.execute(["get system status"]))


MULTI_VDOM_HEADER = "#config-version=FGVM64-7.4.2-FW-build2571-230918:opmode=1:vdom=1:user=admin"


@pytest.mark.parametrize(
    ("config", "said"),
    [
        ("config system global\nend\n", "does not begin with its header"),
        ("", "does not begin with its header"),
        (
            SHOW_FULL_CONFIGURATION.rsplit("    next\nend", 1)[0] + "    next\n",
            "does not end where a configuration ends",
        ),
        (MULTI_VDOM_HEADER + "\nconfig vdom\nedit root\nconfig system interface\nend\n", "has no global part"),
    ],
)
def test_a_configuration_that_is_not_whole_is_an_error_and_never_returned(config, said):
    unit = FakeFortiOS({"show full-configuration": config})

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(unit).get_config())

    assert said in str(caught.value)


def test_a_unit_with_vdoms_is_read_whole_when_its_global_part_is_there():
    config = MULTI_VDOM_HEADER + "\nconfig vdom\nedit root\nnext\nend\nconfig global\nconfig system global\nend\nend\n"
    unit = FakeFortiOS({"show full-configuration": config}, page=2)

    assert asyncio.run(transport_on(unit).get_config()) == config


def test_a_configuration_is_typed_into_a_session_without_blank_lines():
    connection = FakeConnection({})

    asyncio.run(transport_on(connection).apply('config system global\n\n    set hostname "FGT-1"  \nend\n'))

    assert connection.runs == [(None, 'config system global\n    set hostname "FGT-1"\nend\nexit\n')]


def test_an_empty_configuration_is_not_sent():
    connection = FakeConnection({})

    assert asyncio.run(transport_on(connection).apply("\n  \n")) == ""
    assert connection.runs == []


@pytest.mark.parametrize(
    "answer",
    [
        "command parse error before 'hostnam'\nCommand fail. Return code -61",
        "node_check_object fail! for hostname a b\n\nvalue parse error before 'a b'\nCommand fail. Return code -651",
        "Unknown action 0",
    ],
)
def test_a_configuration_the_device_rejects_is_an_error_that_carries_what_it_said(answer):
    connection = FakeConnection({None: answer})

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(connection).apply('config system global\n    set hostnam "x"\nend'))

    assert "The device rejected the configuration: " in str(caught.value)
    assert "hostnam" not in str(caught.value)
    assert "a b" not in str(caught.value)


SECRET = "s3cr3t-Zx9"
SECRET_CONFIGURATION = SHOW_FULL_CONFIGURATION.replace(
    "config system global", f"config system global\n    set password ENC {SECRET}\n    set comments {SECRET}"
)


@pytest.mark.parametrize(
    ("outputs", "options"),
    [
        pytest.param(SECRET_CONFIGURATION.rsplit("end", 1)[0] + f"set {SECRET}\n", {}, id="no-end"),
        pytest.param(f"{SECRET}\n" + SECRET_CONFIGURATION, {}, id="no-header"),
        pytest.param(SECRET_CONFIGURATION, {"page": 4, "cut_after": 1}, id="session-ended"),
        pytest.param(f"{SECRET}\n--More--\n{SECRET}\n", {"pager": False}, id="pager-marker"),
    ],
)
def test_no_error_about_a_read_quotes_what_the_device_printed(outputs, options):
    unit = FakeFortiOS({"show full-configuration": outputs}, **options)

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(unit).get_config())

    said = str(caught.value)
    assert SECRET not in said
    assert "config-version" not in said or "does not begin with its header (#config-version=)" in said
    assert "characters received" in said


def test_a_rejection_that_quotes_a_value_is_not_repeated():
    answer = f"value parse error before '{SECRET}'\nCommand fail. Return code -651"
    connection = FakeConnection({None: f"FGT-1 # set password {SECRET}\n{answer}"})

    with pytest.raises(DriverException) as caught:
        asyncio.run(transport_on(connection).apply(f"set password {SECRET}"))

    assert (
        str(caught.value) == "The device rejected the configuration: value parse error; Command fail; Return code -651"
    )


def test_a_setting_the_device_asks_to_confirm_is_an_error():
    # Without a terminal the question stays unanswered, and FortiOS keeps the old value without reporting an error.
    answer = (
        "FGT-1 (setting) # Port 1514 is different from default port 514.\nDo you want to continue? (y/n)Port set to 514"
    )
    connection = FakeConnection({None: answer})

    with pytest.raises(DriverException, match="asked to confirm"):
        asyncio.run(transport_on(connection).apply("config log syslogd setting\n    set port 1514\nend"))


def test_a_configuration_that_does_not_finish_is_a_connection_timeout(monkeypatch):
    class Stuck:
        async def run(self, command, input=None, check=True):
            await asyncio.sleep(10)

    transport = transport_on(Stuck())
    monkeypatch.setattr(transport, "CONFIG_TIMEOUT", 0.01)

    with pytest.raises(ConnectionTimeout):
        asyncio.run(transport.apply('config system global\n    set hostname "x"\nend'))
