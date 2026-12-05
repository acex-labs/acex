import re

from acex_devkit.drivers import State, Transport
from acex_devkit.models.platform import OS, Vendor
from acex_devkit.models.state import DeviceFacts


class WaystreamIBOSState(State):
    """Checked against an ASR7348-AC on 7.7.21-ED-R."""

    async def get_facts(self, transport: Transport) -> DeviceFacts:
        (version,) = await transport.execute(["show version"])
        system = re.search(r"^System:\s*([^,\s]+)", version, re.MULTILINE)
        serial = re.search(r"^Serial number/Base MAC address:\s*([^/\s]+)/", version, re.MULTILINE)
        release = re.search(r"Intelligent Broadband Operating System \(iBOS\), Version (\S+)", version)
        return DeviceFacts(
            vendor=Vendor.waystream,
            os=OS.waystream_ibos,
            os_version=release.group(1) if release else None,
            hardware_model=system.group(1) if system else None,
            serial_number=serial.group(1) if serial else None,
        )
