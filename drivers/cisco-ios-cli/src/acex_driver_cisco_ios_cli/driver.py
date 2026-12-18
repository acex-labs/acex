from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_cisco_ios_cli.actions import CiscoIOSActions
from acex_driver_cisco_ios_cli.codec import CiscoIOSCodec
from acex_driver_cisco_ios_cli.naming import CiscoInterfaceNaming
from acex_driver_cisco_ios_cli.state import CiscoIOSState
from acex_driver_cisco_ios_cli.transport.transport import CiscoIOSTransport


class CiscoIOSCLIDriver(NetworkElementDriver):
    """Cisco IOS CLI driver."""

    codec_class = CiscoIOSCodec
    transport_class = CiscoIOSTransport
    state_class = CiscoIOSState
    actions_class = CiscoIOSActions
    port_naming_class = CiscoInterfaceNaming

    platforms = [Platform(vendor=Vendor.cisco, os=OS.cisco_ios)]

    keeps_omitted_secret = frozenset({"authenticationUser"})  # `username X privilege 1` keeps X's password

    interface_version = 2
