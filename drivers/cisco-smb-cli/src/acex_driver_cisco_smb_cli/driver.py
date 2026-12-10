from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_cisco_smb_cli.codec import CiscoSMBCodec
from acex_driver_cisco_smb_cli.naming import PortNaming
from acex_driver_cisco_smb_cli.state import CiscoSMBState
from acex_driver_cisco_smb_cli.transport.transport import CiscoSMBTransport


class CiscoSMBCLIDriver(NetworkElementDriver):
    """Cisco Business CLI driver (Catalyst 1300, CBS250, CBS350).

    Checked on a C1300-48T-4G with firmware 4.1.3.36 only: a CBS250 or CBS350, other firmware and a stack have not
    been tried. What it understands of a configuration is what `syntax.py` declares, and the rest is reported as
    unmatched. What it applies is not saved to the startup configuration."""

    codec_class = CiscoSMBCodec
    transport_class = CiscoSMBTransport
    state_class = CiscoSMBState
    port_naming_class = PortNaming

    platforms = [Platform(vendor=Vendor.cisco, os=OS.cisco_smb)]

    interface_version = 2
