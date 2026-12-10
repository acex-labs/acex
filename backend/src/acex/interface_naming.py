"""Interfaces by the device's name and by ACEX's identity, through each node's driver.

Metrics and operational state store the name the device gives an interface; the configuration knows it by its
identity. This turns one into the other, so that a port is the same port in all of them.
"""

import logging

from acex.plugins.neds.manager import NEDManager
from acex_devkit.drivers import InterfaceIdentity, InterfaceNaming
from fastapi import HTTPException

logger = logging.getLogger("acex.interface_naming")


class NodeInterfaceNaming:
    """The interface naming of nodes, each read once: make one per request, since hardware and drivers change."""

    def __init__(self, node_instances, neds: NEDManager | None = None):
        self.node_instances = node_instances
        self.neds = neds or NEDManager()
        self._of: dict[int, InterfaceNaming | None] = {}

    async def of(self, node_id: int) -> InterfaceNaming | None:
        """The node's naming; None when the node, its driver or the driver's naming is missing."""
        if node_id not in self._of:
            self._of[node_id] = await self._read(node_id)
        return self._of[node_id]

    async def identity(self, node_id: int, name: str) -> InterfaceIdentity | None:
        naming = await self.of(node_id)
        return naming.identity(name) if naming else None

    async def name(self, node_id: int, identity: InterfaceIdentity) -> str | None:
        naming = await self.of(node_id)
        return naming.name(identity) if naming else None

    async def _read(self, node_id: int) -> InterfaceNaming | None:
        try:
            node = await self.node_instances.get(str(node_id))
        except HTTPException:
            return None
        ned_id = getattr(node.asset, "ned_id", None)
        driver = self.neds.get_driver_instance(ned_id) if ned_id else None
        if driver is None:
            return None
        try:
            return driver.interface_naming(node)
        except Exception as e:
            logger.warning(f"The interface names of node {node_id} cannot be read through {ned_id}: {e}")
            return None
