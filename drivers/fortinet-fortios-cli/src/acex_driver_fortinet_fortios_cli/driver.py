from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_fortinet_fortios_cli.codec import FortinetFortiOSCodec
from acex_driver_fortinet_fortios_cli.state import FortinetFortiOSState
from acex_driver_fortinet_fortios_cli.transport.transport import FortinetFortiOSTransport


class FortinetFortiOSCLIDriver(NetworkElementDriver):
    """Fortinet FortiOS CLI driver."""

    codec_class = FortinetFortiOSCodec
    transport_class = FortinetFortiOSTransport
    state_class = FortinetFortiOSState

    platforms = [Platform(vendor=Vendor.fortinet, os=OS.fortinet_fortios)]

    interface_version = 2
