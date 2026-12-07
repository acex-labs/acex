"""Waystream switches seen on a device or in a report.

The model names come from what a device printed: `show version` on an MS4026-AC running 6.3.0-ED-R, a report of
`show version` on an MS7048-AC running 7.6.2-GD-R, and an ASR7348-AC running 7.7.21-ED-R. A port layout is declared
only where a device stated one; add the port groups of the others when a datasheet or a device does. Until then such
a model is selectable and has no ports.
"""

from acex_devkit.device_types.waystream.base import WaystreamDevice
from acex_devkit.models.device_type import PortGroup, PortMedia, Speed

NO_PORTS = "No port layout is declared: it has not been checked against a datasheet or a device."


class MS4026AC(WaystreamDevice):
    models: list[str] = ["MS4026-AC"]
    notes: str | None = NO_PORTS


class MS7048AC(WaystreamDevice):
    models: list[str] = ["MS7048-AC"]
    notes: str | None = NO_PORTS


class ASR7348AC(WaystreamDevice):
    """48 2.5GBASE-T ports (`ethernet1/1`-`48`) and 4 10/25G SFP+ uplinks (`ethernet0/1`-`4`)."""

    models: list[str] = ["ASR7348-AC"]
    ports: list[PortGroup] = [
        PortGroup(count=48, speeds=[Speed.gigabit, Speed.two_and_half_gigabit], media=PortMedia.rj45),
        PortGroup(count=4, speeds=[Speed.ten_gigabit, Speed.twentyfive_gigabit], module_index=1, media=PortMedia.sfp28),
    ]
