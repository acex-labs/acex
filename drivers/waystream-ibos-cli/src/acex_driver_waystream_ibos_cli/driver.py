from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_waystream_ibos_cli.codec import WaystreamIBOSCodec
from acex_driver_waystream_ibos_cli.naming import PortNaming
from acex_driver_waystream_ibos_cli.state import WaystreamIBOSState
from acex_driver_waystream_ibos_cli.transport.transport import WaystreamIBOSTransport


class WaystreamIBOSCLIDriver(NetworkElementDriver):
    """Waystream iBOS CLI driver.

    Checked on an ASR7348-AC with iBOS 7.7.21-ED-R only. What it understands of a configuration is what `syntax.py`
    declares, and the rest is reported as unmatched. Changes are live at once and are not written to the startup
    configuration."""

    codec_class = WaystreamIBOSCodec
    transport_class = WaystreamIBOSTransport
    state_class = WaystreamIBOSState
    port_naming_class = PortNaming

    platforms = [Platform(vendor=Vendor.waystream, os=OS.waystream_ibos)]

    interface_version = 2
