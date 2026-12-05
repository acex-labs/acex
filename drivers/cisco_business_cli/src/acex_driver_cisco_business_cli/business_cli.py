from acex_devkit.drivers import NetworkElementDriver
from acex_devkit.models.ned import Platform
from acex_devkit.models.platform import OS, Vendor

from acex_driver_cisco_business_cli.codec import CiscoBusinessCodec
from acex_driver_cisco_business_cli.state import CiscoBusinessState
from acex_driver_cisco_business_cli.transport.transport import CiscoBusinessTransport


class CiscoBusinessCLIDriver(NetworkElementDriver):
    """Cisco Business CLI driver (Catalyst 1300, CBS250, CBS350).

    Checked on a C1300-48T-4G with firmware 4.1.3.36 only: a CBS250 or CBS350, other firmware and a stack have not
    been tried. What it understands of a configuration is what `syntax.py` declares, and the rest is reported as
    unmatched. What it applies is not saved to the startup configuration."""

    codec_class = CiscoBusinessCodec
    transport_class = CiscoBusinessTransport
    state_class = CiscoBusinessState

    platforms = [Platform(vendor=Vendor.cisco, os=OS.cisco_business)]

    interface_version = 2
