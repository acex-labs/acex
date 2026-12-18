from acex_devkit.configdiffer import Diff
from acex_devkit.drivers.mapper.syntax import Tree
from acex_devkit.models.composed_configuration import ComposedConfiguration, TunnelInterface

from acex_driver_fortinet_fortios_cli.syntax import Quoted, Secret

# FortiOS takes a tunnel name of at most 15 characters, and makes the tunnel's interface with it.
NAME_LENGTH = 15


def touched(diff: Diff) -> set[str]:
    """The names of the IPsec tunnels, and of the interfaces that may be tunnels, that a diff adds or changes."""
    names: set[str] = set()
    for change in diff.added + diff.changed:
        if change.path[:2] == ["ipsec", "tunnels"] and len(change.path) >= 3:
            names.add(change.path[2])
        elif change.path[:1] == ["interfaces"] and len(change.path) >= 2:
            names.add(change.path[1])
    return names


def tunnels_after(diff: Diff) -> set[str]:
    """The tunnels the device has once the diff is applied: those it has, and those the diff adds, which a tunnel
    interface in the diff is made with."""
    names = set(diff.observed.ipsec.tunnels or {}) if diff.observed is not None and diff.observed.ipsec else set()
    return names | {c.path[2] for c in diff.added if c.path[:2] == ["ipsec", "tunnels"] and len(c.path) >= 3}


def problems(config: ComposedConfiguration, only: set[str] | None = None, present: set[str] | None = None) -> list[str]:
    """What FortiOS would refuse in the IPsec tunnels and tunnel interfaces of a tree, all at once, found before
    anything is sent: FortiOS answers one line at a time, and what came before stays. `only` limits what is looked at
    to the names it holds, but a tunnel is still compared with all the others. `present` holds the tunnels the device
    will have, which a tunnel interface needs one of; by default those of the tree."""
    tunnels = config.ipsec.tunnels if config.ipsec and config.ipsec.tunnels else {}
    found: list[str] = []
    peers: dict[tuple[str, str], list[str]] = {}
    for name, tunnel in tunnels.items():
        ike = tunnel.ike
        interface, peer = Tree.value(ike, "local_interface"), Tree.value(ike, "remote_address")
        if interface is not None and peer is not None:
            peers.setdefault((interface, peer), []).append(name)
        if only is not None and name not in only:
            continue
        label = f"IPsec tunnel {name!r}"
        if len(name) > NAME_LENGTH:
            found.append(
                f"{label}: FortiOS takes at most {NAME_LENGTH} characters in a tunnel name, this has {len(name)}"
            )
        elif Quoted().render(name) is None:
            found.append(f"{label}: the name cannot be written")
        if interface is None or peer is None:
            found.append(f"{label}: FortiOS needs the interface the tunnel leaves by and the address of the peer")
        key = Tree.value(ike, "pre_shared_key")
        if key is not None and Secret().render(key) is None:
            found.append(f"{label}: the pre-shared key cannot be written")
        if interface is not None and Quoted().render(interface) is None:
            found.append(f"{label}: the interface name cannot be written")
    for (interface, peer), names in peers.items():
        if len(names) > 1 and (only is None or only & set(names)):
            found.append(
                f"IPsec tunnels {', '.join(repr(n) for n in names)} all go to {peer} from {interface}: "
                f"FortiOS takes one tunnel to a peer on an interface"
            )
    for name, interface in config.interfaces.items():
        if not isinstance(interface, TunnelInterface) or (only is not None and name not in only):
            continue
        label = f"Tunnel interface {name!r}"
        target = interface.ipsec_tunnel.pointer if interface.ipsec_tunnel is not None else None
        if len(name) > NAME_LENGTH:
            found.append(
                f"{label}: FortiOS takes at most {NAME_LENGTH} characters in an interface name, this has {len(name)}"
            )
        if target is None:
            found.append(f"{label}: FortiOS makes a tunnel interface with an IPsec tunnel, so it has to point at one")
        elif target != f"ipsec.tunnels.{name}":
            named = target.rsplit(".", 1)[-1]
            found.append(f"{label}: FortiOS names a tunnel's interface after it, so this one has to be named {named!r}")
        elif name not in tunnels:
            found.append(f"{label}: the IPsec tunnel it points at is not in the configuration")
        elif present is not None and name not in present:
            found.append(f"{label}: the device has no IPsec tunnel {name!r}, so the interface cannot be written alone")
    return found
