"""Juniper Mist access points are declared hardware, running Mist firmware rather than Junos."""

import pytest
from acex_devkit import device_types
from acex_devkit.models.asset import Asset
from acex_devkit.models.platform import OS, Vendor


def test_every_mist_access_point_runs_mist_firmware_does_not_stack_and_declares_no_ports():
    declared = device_types.device_types(os=OS.juniper_mist)

    assert declared
    assert all(d.vendor == Vendor.juniper and not d.stackable and d.interfaces() == [] for d in declared)


def test_the_ex_switches_still_run_junos_only():
    assert all(d.os == [OS.juniper_junos] for d in device_types.device_types(os=OS.juniper_junos))


@pytest.mark.parametrize("model", ["AP43", "ap43", "AP45E", "AP12", "BT11"])
def test_an_access_point_is_found_by_its_model(model):
    assert device_types.get(model).os == [OS.juniper_mist]


def test_an_asset_can_be_a_mist_access_point_on_its_firmware():
    asset = Asset(
        vendor=Vendor.juniper,
        serial_number="A0123456789AB",
        os=OS.juniper_mist,
        hardware_model="AP43",
        os_version="0.15.35064",
    )

    assert (asset.vendor, asset.os, asset.os_version) == (Vendor.juniper, OS.juniper_mist, "0.15.35064")


def test_an_asset_on_mist_firmware_rejects_a_junos_version():
    with pytest.raises(ValueError):
        Asset(vendor=Vendor.juniper, serial_number="A0123456789AB", os=OS.juniper_mist, os_version="22.4R1.10")
