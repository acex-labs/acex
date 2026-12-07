"""Every installed driver is named after its NED id, as docs/components/drivers.md (Naming) sets out."""

import re
from importlib.metadata import entry_points

import pytest

DRIVERS = sorted(entry_points(group="acex.neds"), key=lambda entry_point: entry_point.name)
EACH_DRIVER = pytest.mark.parametrize("driver", DRIVERS, ids=[entry_point.name for entry_point in DRIVERS])


def test_every_driver_of_this_repository_is_installed():
    assert [entry_point.name for entry_point in DRIVERS] == [
        "cisco-ios-cli",
        "cisco-iosxe-cli",
        "cisco-smb-cli",
        "fortinet-fortios-cli",
        "juniper-junos-cli",
        "waystream-ibos-cli",
    ]


@EACH_DRIVER
def test_the_distribution_is_acex_driver_and_the_ned_id(driver):
    assert driver.dist.name == f"acex-driver-{driver.name}"


@EACH_DRIVER
def test_the_class_is_in_the_driver_module_of_the_package_named_after_the_ned_id(driver):
    assert driver.module == f"acex_driver_{driver.name.replace('-', '_')}.driver"


@EACH_DRIVER
def test_the_ned_id_is_an_os_the_driver_declares_and_one_word_for_the_transport(driver):
    declared = {platform.os.value.replace("_", "-") for platform in driver.load().platforms}

    assert any(re.fullmatch(rf"{re.escape(os)}-[a-z0-9]+", driver.name) for os in declared), declared


@EACH_DRIVER
def test_the_class_name_is_capwords_and_ends_in_driver(driver):
    assert re.fullmatch(r"[A-Z][A-Za-z0-9]*Driver", driver.attr)
