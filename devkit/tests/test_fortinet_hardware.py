"""The FortiGate models the catalog knows, by the name the device reports."""

from acex_devkit import device_types
from acex_devkit.models.platform import OS, Vendor


def test_a_40f_with_an_lte_modem_is_known_by_the_name_it_reports():
    """`get system status` on the unit says FortiGate-40F-3G4G. It is a model of its own, not another spelling of the
    plain 40F: it has its own firmware image, so a software policy for one is not a policy for the other."""
    modem = device_types.get("FortiGate-40F-3G4G")
    plain = device_types.get("FortiGate-40F")

    assert modem.vendor == Vendor.fortinet and modem.os == [OS.fortinet_fortios]
    assert device_types.get("fg-40f-3g4g") == modem
    assert type(modem) is not type(plain)
    assert sum(g.count for g in modem.ports) == sum(g.count for g in plain.ports) == 5
