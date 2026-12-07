"""How iBOS names the interface at a position on a node's hardware."""

import logging
import re
from typing import Any

from acex_devkit import device_types
from acex_devkit.drivers.mapper import Context
from acex_devkit.models.node_response import NodeInstance

log = logging.getLogger(__name__)

# `ethernet1/N` are the access ports, the model's module 0, and `ethernet0/N` the uplinks, its module 1.
SLOT_OF_MODULE = {0: 1, 1: 0}
MODULE_OF_SLOT = {slot: module for module, slot in SLOT_OF_MODULE.items()}
NAME = re.compile(r"ethernet(?P<slot>\d+)/(?P<port>\d+)")


class PortNaming:
    """Seen on an ASR7348-AC. Switches that name their ports `gigabitethernetN` (MS4000, ASR6000) are not handled."""

    def __init__(self, node: NodeInstance | None):
        asset: Any = getattr(node, "asset", None)
        device = device_types.get(asset.hardware_model) if getattr(asset, "hardware_model", None) else None
        self.slots = device.interfaces() if device else []
        """Empty where the hardware's ports are not declared; then any position is taken."""

    def name(self, values: dict[str, Any]) -> str | None:
        """The port's name, or None when the hardware has no port at its position."""
        position = (values.get("module_index") or 0, values["index"])
        slot = SLOT_OF_MODULE.get(position[0])
        missing = self.slots and all((s.module_index, s.index) != position for s in self.slots)
        if values.get("stack_index") or slot is None or missing:
            log.info(f"no port at module {position[0]}, index {position[1]} on this hardware; not rendered")
            return None
        return f"ethernet{slot}/{position[1] + 1}"

    @staticmethod
    def position(name: str) -> dict[str, Any]:
        """The position fields a port name stands for; empty for a name that is not a physical port."""
        match = NAME.fullmatch(name)
        if match is None or int(match["port"]) < 1 or int(match["slot"]) not in MODULE_OF_SLOT:
            return {}
        return {"module_index": MODULE_OF_SLOT[int(match["slot"])], "index": int(match["port"]) - 1}


class WaystreamContext(Context):
    def __init__(self, node: NodeInstance | None):
        super().__init__(node)
        self.naming = PortNaming(node)
