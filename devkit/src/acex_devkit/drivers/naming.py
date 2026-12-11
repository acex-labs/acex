"""How a driver names a node's interfaces, as a contract: ACEX's identity of an interface and the name the device
gives it, both ways. Metrics and operational state store the device's name; this turns it into the identity the
configuration has, so that a port is the same port everywhere."""

from typing import Any, Protocol

from pydantic import BaseModel


class InterfaceIdentity(BaseModel):
    """An interface as the configuration model knows it: its type and its position on the node's hardware."""

    type: str
    stack_index: int = 0
    module_index: int = 0
    index: int


class InterfaceNaming(Protocol):
    def name(self, identity: InterfaceIdentity) -> str | None:
        """The name the device gives the interface; None when the node has no such interface."""
        ...

    def identity(self, name: str) -> InterfaceIdentity | None:
        """The interface a name stands for; None for a name the driver cannot place."""
        ...


class PortNames(Protocol):
    """What a driver's naming class of physical ports does: a name from a position, and a position from a name, the
    position as the fields `stack_index`, `module_index` and `index`."""

    def name(self, values: dict[str, Any]) -> str | None: ...

    def position(self, name: str) -> dict[str, Any] | None: ...


class PortNaming:
    """`InterfaceNaming` over a driver's naming class of physical ports, the front-panel Ethernet ports."""

    TYPE = "ethernetCsmacd"

    def __init__(self, ports: PortNames):
        self.ports = ports

    def name(self, identity: InterfaceIdentity) -> str | None:
        if identity.type != self.TYPE:
            return None
        return self.ports.name(identity.model_dump(include={"stack_index", "module_index", "index"}))

    def identity(self, name: str) -> InterfaceIdentity | None:
        position = self.ports.position(name)
        if not position:
            return None
        return InterfaceIdentity(
            type=self.TYPE,
            stack_index=position.get("stack_index") or 0,
            module_index=position.get("module_index") or 0,
            index=position["index"],
        )
