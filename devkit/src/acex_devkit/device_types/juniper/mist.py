"""Juniper Mist access points and the BT11 BLE point.

The model names are as the Mist dashboard writes them. An E after the number is the model for external antennas. The
list comes from Juniper's product line, not from observed devices; add a model when one turns up that is not here.
"""

from acex_devkit.device_types.juniper.base import JuniperMistAccessPoint


class AP12(JuniperMistAccessPoint):
    models: list[str] = ["AP12"]


class AP21(JuniperMistAccessPoint):
    models: list[str] = ["AP21"]


class AP24(JuniperMistAccessPoint):
    models: list[str] = ["AP24"]


class AP32(JuniperMistAccessPoint):
    models: list[str] = ["AP32"]


class AP32E(JuniperMistAccessPoint):
    models: list[str] = ["AP32E"]


class AP33(JuniperMistAccessPoint):
    models: list[str] = ["AP33"]


class AP34(JuniperMistAccessPoint):
    models: list[str] = ["AP34"]


class AP41(JuniperMistAccessPoint):
    models: list[str] = ["AP41"]


class AP41E(JuniperMistAccessPoint):
    models: list[str] = ["AP41E"]


class AP43(JuniperMistAccessPoint):
    models: list[str] = ["AP43"]


class AP43E(JuniperMistAccessPoint):
    models: list[str] = ["AP43E"]


class AP45(JuniperMistAccessPoint):
    models: list[str] = ["AP45"]


class AP45E(JuniperMistAccessPoint):
    models: list[str] = ["AP45E"]


class AP47(JuniperMistAccessPoint):
    models: list[str] = ["AP47"]


class AP61(JuniperMistAccessPoint):
    models: list[str] = ["AP61"]


class AP61E(JuniperMistAccessPoint):
    models: list[str] = ["AP61E"]


class AP63(JuniperMistAccessPoint):
    models: list[str] = ["AP63"]


class AP63E(JuniperMistAccessPoint):
    models: list[str] = ["AP63E"]


class AP64(JuniperMistAccessPoint):
    models: list[str] = ["AP64"]


class BT11(JuniperMistAccessPoint):
    models: list[str] = ["BT11"]
