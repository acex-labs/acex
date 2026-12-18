"""
FortiOS settings of an interface that no other vendor has.

Renders to ``set interface``, ``set role`` and ``set allowaccess`` in the interface's entry. A VLAN is given the
interface it sits on here, since a FortiOS interface is named freely and the name says nothing of its parent.

An interface on FortiOS always has a role and a list of services, so declaring this augment declares both: the role
is ``undefined`` and no service answers unless it says otherwise, and what the device has beyond that is unset.
"""

from typing import Literal

from acex.configuration.components.augments.base import Augment
from acex.configuration.components.interfaces import Loopback, Subinterface
from acex_devkit.models import AttributeValue
from acex_devkit.models.composed_configuration import AugmentAttributes


class FortinetFortiOSInterfaceAttributes(AugmentAttributes):
    "The interface a VLAN sits on, what FortiOS uses an interface for, and the services that answer on it."

    type: Literal["fortinet_fortios_interface"] = "fortinet_fortios_interface"
    parent: AttributeValue[str] | None = None
    role: AttributeValue[Literal["lan", "wan", "dmz", "undefined"]] | None = None
    allowaccess: AttributeValue[list[str]] | None = None


class FortinetFortiOSInterface(Augment):
    type = "fortinet_fortios_interface"
    model_cls = FortinetFortiOSInterfaceAttributes
    valid_targets = (Subinterface, Loopback)
    default_vendor = "fortinet"

    def pre_init(self):
        super().pre_init()
        self.kwargs.setdefault("role", "undefined")
        self.kwargs["allowaccess"] = sorted(set(self.kwargs.get("allowaccess") or []))
