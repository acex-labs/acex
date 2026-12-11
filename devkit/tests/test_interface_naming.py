"""An interface by the device's name and by ACEX's identity, through a driver's naming class of ports."""

from acex_devkit.drivers import InterfaceIdentity, NetworkElementDriver, PortNaming


class Ports:
    """A naming class as drivers write them: `Port{module}/{index + 1}`."""

    def __init__(self, node):
        self.node = node

    def name(self, values):
        return None if values.get("stack_index") else f"Port{values['module_index']}/{values['index'] + 1}"

    def position(self, name):
        if not name.startswith("Port"):
            return {}
        module, number = name[4:].split("/")
        return {"module_index": int(module), "index": int(number) - 1}


def test_a_port_is_named_from_its_identity_and_placed_from_its_name():
    naming = PortNaming(Ports(None))
    identity = InterfaceIdentity(type="ethernetCsmacd", module_index=1, index=3)

    assert naming.name(identity) == "Port1/4"
    assert naming.identity("Port1/4") == identity
    assert naming.identity("Vlan10") is None


def test_only_physical_ports_are_named():
    assert PortNaming(Ports(None)).name(InterfaceIdentity(type="l3ipvlan", index=10)) is None


class Named(NetworkElementDriver):
    port_naming_class = Ports


class Unnamed(NetworkElementDriver):
    pass


def test_a_driver_with_a_naming_class_names_the_ports_of_a_node():
    naming = Named().interface_naming(node="a node")

    assert naming.ports.node == "a node"
    assert Unnamed().interface_naming(node="a node") is None
