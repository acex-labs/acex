from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_cisco_iosxe_cli.actions import CiscoIOSXEActions
from acex_driver_cisco_iosxe_cli.codec import CiscoIOSXECodec
from acex_driver_cisco_iosxe_cli.naming import CiscoInterfaceNaming
from acex_driver_cisco_iosxe_cli.state import CiscoIOSXEState
from acex_driver_cisco_iosxe_cli.transport.transport import CiscoIOSXETransport


class CiscoIOSXECLIDriver(NetworkElementDriver):
    """Cisco IOS-XE CLI driver."""

    codec_class = CiscoIOSXECodec
    transport_class = CiscoIOSXETransport
    state_class = CiscoIOSXEState
    actions_class = CiscoIOSXEActions
    port_naming_class = CiscoInterfaceNaming

    platforms = [Platform(vendor=Vendor.cisco, os=OS.cisco_iosxe)]

    keeps_omitted_secret = frozenset({"authenticationUser"})  # `username X privilege 1` keeps X's password

    # 3: the actions take the params of devkit's action list, which a process of interface 2 does not have.
    interface_version = 3
