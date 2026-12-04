import re

from acex_devkit.drivers import State, Transport
from acex_devkit.models.platform import OS, Vendor
from acex_devkit.models.state import DeviceFacts


class CiscoBusinessState(State):
    """Checked against a C1300-48T-4G on 4.1.3.36. A stack has not been seen."""

    async def get_facts(self, transport: Transport) -> DeviceFacts:
        inventory, version = await transport.execute(["show inventory", "show version"])
        # The first entry with a product id is the switch itself, unit 1 of a stack.
        unit = re.search(r"\bPID:\s*(\S+)\s+VID:.*?\bSN:\s*(\S+)", inventory)
        active = re.search(r"^Active-image:.*\n\s*Version:\s*(\S+)", version, re.MULTILINE)
        return DeviceFacts(
            vendor=Vendor.cisco,
            os=OS.cisco_business,
            os_version=active.group(1) if active else None,
            hardware_model=unit.group(1) if unit else None,
            serial_number=unit.group(2) if unit else None,
        )
