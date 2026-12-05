"""How Cisco Business names a physical port at a position on a node's hardware."""

import logging
import re
from typing import Any

from acex_devkit import device_types
from acex_devkit.drivers.mapper import Context
from acex_devkit.models.device_type import InterfaceSlot, Speed
from acex_devkit.models.node_response import NodeInstance

log = logging.getLogger(__name__)

PREFIXES = {Speed.gigabit: "GigabitEthernet", Speed.ten_gigabit: "TenGigabitEthernet"}
NAME = re.compile(rf"(?P<prefix>{'|'.join(PREFIXES.values())})(?P<number>\d+)")


class PortNaming:
    """Ports are numbered from one for each speed: `GigabitEthernet1`-`52` on a C1300-48T-4G, and on a model with
    10G uplinks `GigabitEthernet1`-`24` and `TenGigabitEthernet1`-`4`. Positions are devkit's zero-based
    `InterfaceSlot`.

    Seen on a C1300-48T-4G. The `TenGigabitEthernet` numbering is from Cisco's documentation, not from a device.
    A stack names its ports differently and is not handled."""

    def __init__(self, node: NodeInstance | None):
        asset: Any = getattr(node, "asset", None)
        device = device_types.get(asset.hardware_model) if getattr(asset, "hardware_model", None) else None
        if asset is not None and device is None:
            log.warning("The hardware model is not a declared device type, so its ports can't be named")
        self.known = node is not None
        """Without a node there is no hardware to name ports from; they keep the name the model gives."""
        self.slots: list[InterfaceSlot] = device.interfaces() if device else []

    def of_speed(self, speed: int) -> list[InterfaceSlot]:
        return [slot for slot in self.slots if max(slot.speed_capabilities) == speed]

    def name(self, values: dict[str, Any]) -> str | None:
        """The port's name, or None when the hardware has no port at its position."""
        if values.get("stack_index"):
            return None
        position = (values.get("module_index") or 0, values["index"])
        for speed, prefix in PREFIXES.items():
            for number, slot in enumerate(self.of_speed(speed), start=1):
                if (slot.module_index, slot.index) == position:
                    return f"{prefix}{number}"
        log.info(f"no port at module {position[0]}, index {position[1]} on this hardware; not rendered")
        return None

    def top_speed(self, position: dict[str, Any]) -> int | None:
        """The fastest the port at a position runs, in the model's kbit/s."""
        at = (position.get("module_index"), position.get("index"))
        slot = next((slot for slot in self.slots if (slot.module_index, slot.index) == at), None)
        return int(max(slot.speed_capabilities)) if slot else None

    def position(self, name: str) -> dict[str, Any]:
        """The position fields a port name stands for; empty for a name that is not a physical port."""
        match = NAME.fullmatch(name)
        if match is None or int(match["number"]) < 1:
            return {}
        number = int(match["number"])
        slots = self.of_speed(next(speed for speed, prefix in PREFIXES.items() if prefix == match["prefix"]))
        if number <= len(slots):
            return {"module_index": slots[number - 1].module_index, "index": slots[number - 1].index}
        return {"module_index": 0, "index": number - 1}


class CiscoBusinessContext(Context):
    def __init__(self, node: NodeInstance | None):
        super().__init__(node)
        self.naming = PortNaming(node)
