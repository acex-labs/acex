import ipaddress
import re
from typing import Any

from acex.configuration.components.base_component import ConfigComponent
from acex_devkit.models.attribute_value import AttributeValue
from acex_devkit.models.external_value import ExternalValue
from acex_devkit.models.ipsec import IpsecChild, IpsecIke, IpsecTunnelAttributes

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

CIPHERS = ("aes128", "aes192", "aes256", "3des")
AEAD_CIPHERS = ("aes128gcm", "aes256gcm", "chacha20poly1305")  # no integrity algorithm of their own
HASHES = ("sha1", "sha256", "sha384", "sha512", "md5")
PRF_HASHES = ("sha1", "sha256", "sha384", "sha512")
DH_GROUPS = (1, 2, 5, 14, 15, 16, 17, 18, 19, 20, 21, 27, 28, 29, 30, 31, 32)
MIN_KEY_LENGTH = 6


def concrete(attribute: Any) -> Any:
    """What an attribute holds, or None when it is unset or a value still to be fetched from elsewhere."""
    if not isinstance(attribute, AttributeValue) or isinstance(attribute.value, ExternalValue):
        return None
    return attribute.value


def name_problem(name: Any, what: str) -> str | None:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        return f"the {what} name {name!r} must be letters, digits, '-' and '_', and start with a letter or a digit"
    return None


def proposal_problem(proposal: Any, ike: bool) -> str | None:
    """Why a proposal is not one. An IKE proposal is `aes256-sha256`, or an AEAD algorithm with the hash of its key
    exchange, `aes256gcm-prfsha384`. A child proposal is `aes256-sha256`, or an AEAD algorithm alone, `aes256gcm`."""
    if not isinstance(proposal, str):
        return f"{proposal!r} is not text"
    cipher, _, rest = proposal.partition("-")
    if cipher in AEAD_CIPHERS:
        if not ike:
            return f"{proposal!r}: {cipher} has no integrity algorithm, write {cipher}" if rest else None
        if rest.startswith("prf") and rest[3:] in PRF_HASHES:
            return None
        return f"{proposal!r}: with {cipher} an IKE proposal names the hash of the key exchange, as {cipher}-prfsha256"
    if cipher in CIPHERS:
        return None if rest in HASHES else f"{proposal!r}: {cipher} needs an integrity algorithm, as {cipher}-sha256"
    return f"{proposal!r}: unknown encryption {cipher!r}; known are {', '.join((*CIPHERS, *AEAD_CIPHERS))}"


def list_problems(label: str, values: Any, valid: Any) -> list[str]:
    """What is wrong with a list that must have an entry and hold none twice; `valid` says why an entry is not one."""
    if not isinstance(values, list) or not values:
        return [f"{label} must be a list with at least one entry"]
    found = [f"{label}: {why}" for value in values if (why := valid(value))]
    repeated = sorted({str(v) for v in values if values.count(v) > 1})
    return found + ([f"{label} lists {', '.join(repeated)} more than once"] if repeated else [])


def group_problem(group: Any) -> str | None:
    if group in DH_GROUPS and not isinstance(group, bool):
        return None
    return f"no such Diffie-Hellman group {group!r}; known are {', '.join(map(str, DH_GROUPS))}"


def interface_address_problem(address: Any, label: str) -> str | None:
    """An IPv4 address with its prefix length, as `198.18.0.1/32`."""
    if not isinstance(address, str) or "/" not in address:
        return f"{label} {address!r} must be an IPv4 address with its prefix length, as 198.18.0.1/32"
    try:
        interface = ipaddress.IPv4Interface(address)
    except ValueError:
        return f"{label} {address!r} is not an IPv4 address with a prefix length"
    if interface.ip.is_unspecified or interface.ip.is_multicast:
        return f"{label} {address!r} is not an address an interface can have"
    return None


class IpsecTunnel(ConfigComponent):
    """
    A site-to-site IPsec tunnel: the IKE security association with the peer and the child security association that
    carries the traffic. The traffic goes in a Tunnel interface that points at it.

    What a device needs to bring the tunnel up is required: an IKE version, the peer, the interface it leaves by, a key,
    and proposals and Diffie-Hellman groups for IKE, and proposals for the child. Everything that is wrong is reported
    at once.
    """

    type = "ipsec_tunnel"
    model_cls = IpsecTunnelAttributes

    def _validate_model(self, kwargs) -> IpsecTunnelAttributes:
        model = super()._validate_model(kwargs)
        problems = self.problems(model)
        if problems:
            raise ValueError(f"IpsecTunnel {kwargs.get('name')!r} cannot be made:\n  - " + "\n  - ".join(problems))
        return model

    REQUIRED_IKE = ("version", "local_interface", "remote_address", "pre_shared_key", "proposals", "dh_groups")

    @classmethod
    def problems(cls, model: IpsecTunnelAttributes) -> list[str]:
        ike, child = model.ike or IpsecIke(), model.child or IpsecChild()
        found = [p for p in [name_problem(concrete(model.name), "tunnel")] if p]
        required = [("ike", ike, field) for field in cls.REQUIRED_IKE] + [("child", child, "proposals")]
        missing = [f"{label}.{field}" for label, owner, field in required if getattr(owner, field) is None]
        if missing:
            found.append(f"{', '.join(missing)} must be given")
        return found + cls.ike_problems(ike) + cls.child_problems(child)

    @staticmethod
    def ike_problems(ike: IpsecIke) -> list[str]:
        found: list[str] = []
        version = concrete(ike.version)
        if version is not None and (version not in (1, 2) or isinstance(version, bool)):
            found.append(f"ike.version is {version!r}, it must be 1 or 2")
        interface = concrete(ike.local_interface)
        if interface is not None and (not isinstance(interface, str) or not interface.strip()):
            found.append("ike.local_interface must be the name of an interface")
        remote = concrete(ike.remote_address)
        if remote is not None:
            try:
                if ipaddress.ip_address(remote).is_unspecified:
                    found.append(f"ike.remote_address {remote!r} is not the address of a peer")
            except ValueError:
                found.append(f"ike.remote_address {remote!r} is not an IP address")
        key = concrete(ike.pre_shared_key)
        if key is not None:
            if not isinstance(key, str) or len(key) < MIN_KEY_LENGTH:
                found.append(f"ike.pre_shared_key must be at least {MIN_KEY_LENGTH} characters")
            elif any(ord(character) < 32 for character in key):
                found.append("ike.pre_shared_key must not hold a line break or another control character")
        proposals = concrete(ike.proposals)
        if proposals is not None:
            problems = list_problems("ike.proposals", proposals, lambda p: proposal_problem(p, ike=True))
            found += problems
            if not problems and version == 1 and any(p.split("-")[0] in AEAD_CIPHERS for p in proposals):
                found.append("ike.proposals: gcm and chacha20poly1305 are for IKE version 2, and ike.version is 1")
        groups = concrete(ike.dh_groups)
        if groups is not None:
            found += list_problems("ike.dh_groups", groups, group_problem)
        return found

    @staticmethod
    def child_problems(child: IpsecChild) -> list[str]:
        found: list[str] = []
        proposals = concrete(child.proposals)
        if proposals is not None:
            found += list_problems("child.proposals", proposals, lambda p: proposal_problem(p, ike=False))
        groups = concrete(child.dh_groups)
        if groups is not None:
            found += list_problems("child.dh_groups", groups, group_problem)
        return found
