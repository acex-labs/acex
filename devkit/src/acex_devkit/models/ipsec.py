from typing import Annotated, ClassVar

from pydantic import BaseModel

from acex_devkit.models.attribute_value import AttributeValue
from acex_devkit.models.augment import Augmentable
from acex_devkit.models.container_entry import ContainerEntry
from acex_devkit.models.field_hints import Allowed


class IpsecIke(BaseModel):
    "The IKE security association with the peer: how the two ends find each other and prove who they are."

    version: Annotated[AttributeValue[int] | None, Allowed(1, 2)] = None
    local_interface: AttributeValue[str] | None = None  # The interface the tunnel leaves by, as the device names it.
    remote_address: AttributeValue[str] | None = None  # The peer's address.
    pre_shared_key: AttributeValue[str] | None = None
    # A proposal is an encryption and an integrity algorithm joined by a dash, `aes256-sha256`, or an AEAD algorithm
    # with the hash the key exchange uses, `aes256gcm-prfsha384`.
    proposals: AttributeValue[list[str]] | None = None
    dh_groups: AttributeValue[list[int]] | None = None  # Diffie-Hellman groups, by number: 14, 19, 20, 21.


class IpsecChild(BaseModel):
    "The child security association that carries the traffic."

    # A proposal is an encryption and an integrity algorithm joined by a dash, `aes256-sha256`, or an AEAD algorithm
    # alone, `aes256gcm`.
    proposals: AttributeValue[list[str]] | None = None
    dh_groups: AttributeValue[list[int]] | None = None  # Diffie-Hellman groups for perfect forward secrecy.
    auto_negotiate: AttributeValue[bool] | None = None  # Bring the tunnel up without waiting for traffic.


class IpsecTunnelAttributes(ContainerEntry, Augmentable):
    "A site-to-site IPsec tunnel. The traffic goes in a tunnel interface that points at it."

    identity_fields: ClassVar[tuple[str, ...]] = ("name",)
    name: AttributeValue[str]
    ike: IpsecIke | None = IpsecIke()
    child: IpsecChild | None = IpsecChild()


class Ipsec(BaseModel):
    tunnels: dict[str, IpsecTunnelAttributes] | None = {}
