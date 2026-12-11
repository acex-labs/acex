"""Every OS must declare a version scheme, and every scheme must hold."""

import pytest
from acex_devkit.models.asset import Asset
from acex_devkit.models.os_version import OsVersionScheme
from acex_devkit.models.platform import OS, Vendor


def test_every_os_declares_a_scheme():
    """Asset rejects a version it cannot check, so no OS may be left undeclared."""
    missing = [os.value for os in OS if OsVersionScheme.for_os(os) is None]
    assert not missing, f"OS without a declared version scheme: {missing}"


@pytest.mark.parametrize("os", list(OS))
def test_declared_examples_are_accepted(os):
    scheme = OsVersionScheme.for_os(os)
    assert scheme.examples, f"{os.value} declares no examples"
    for example in scheme.examples:
        assert scheme.accepts(example)


@pytest.mark.parametrize("os", list(OS))
def test_examples_round_trip_through_asset(os):
    scheme = OsVersionScheme.for_os(os)
    for example in scheme.examples:
        asset = Asset(
            vendor=Vendor.cisco,
            serial_number="SN1",
            os=os,
            hardware_model="x",
            os_version=example,
        )
        assert asset.os_version == example


def test_junk_is_rejected():
    scheme = OsVersionScheme.for_os(OS.cisco_iosxe)
    for junk in ["nonsense", "17.9", "", "   "]:
        with pytest.raises(ValueError):
            scheme.check(junk)


def test_ordering_is_semantic():
    """String sorting gets 17.9 vs 17.12 and 9.3 vs 10.2 wrong; the scheme must not."""
    scheme = OsVersionScheme.for_os(OS.cisco_iosxe)
    versions = [scheme.normalize(v) for v in ["17.12.3a", "17.9.4", "16.12.5b", "17.9.4a"]]
    assert [str(v) for v in sorted(versions)] == ["16.12.5b", "17.9.4", "17.9.4a", "17.12.3a"]


def test_undiscovered_asset_needs_no_version():
    asset = Asset(vendor=Vendor.juniper, serial_number="JN1", os=OS.juniper_junos, hardware_model="EX4400-24X")
    assert asset.os_version is None


def test_ibos_versions_as_the_device_prints_them_are_accepted():
    scheme = OsVersionScheme.for_os(OS.waystream_ibos)
    for version in ["6.3.0-ED-R", "6.3.5-ED-R", "7.6.2-GD-R", "6.1.0-ED-RC2", "3.21.4-ED-R", "6.3.5"]:
        assert scheme.accepts(version), version
    for junk in ["nonsense", "6.3", "6.3.5-", "-ED-R", "ibos-ms4k-6.3.5-ED-R"]:
        assert not scheme.accepts(junk), junk


def test_ibos_versions_are_ordered_by_their_numbers_and_not_as_strings():
    scheme = OsVersionScheme.for_os(OS.waystream_ibos)
    versions = [scheme.normalize(v) for v in ["7.6.2-GD-R", "6.3.5-ED-R", "6.10.0-ED-R", "6.3.0-ED-R"]]
    assert [str(v) for v in sorted(versions)] == ["6.3.0-ED-R", "6.3.5-ED-R", "6.10.0-ED-R", "7.6.2-GD-R"]


def test_an_ibos_asset_takes_the_version_of_its_show_version():
    asset = Asset(
        vendor=Vendor.waystream,
        serial_number="0008AE00D004",
        os=OS.waystream_ibos,
        hardware_model="MS4026-AC",
        os_version="6.3.0-ED-R",
    )
    assert asset.os_version == "6.3.0-ED-R"


def test_routeros_versions_as_the_device_reports_them_are_accepted():
    scheme = OsVersionScheme.for_os(OS.mikrotik_routeros)
    for version in ["6.49.17", "7.16.1", "7.17", "7.17rc3", "7.17beta2", "7.9"]:
        assert scheme.accepts(version), version
    for junk in ["nonsense", "7", "7.17 (stable)", "v7.17", "7.17.", "7.17rc"]:
        assert not scheme.accepts(junk), junk


def test_routeros_versions_are_ordered_by_their_numbers_and_not_as_strings():
    scheme = OsVersionScheme.for_os(OS.mikrotik_routeros)
    versions = [scheme.normalize(v) for v in ["7.17", "6.49.17", "7.9", "7.16.1", "7.17.1"]]
    assert [str(v) for v in sorted(versions)] == ["6.49.17", "7.9", "7.16.1", "7.17", "7.17.1"]


def test_a_routeros_release_of_two_numbers_is_the_one_with_a_fix_number_of_zero():
    scheme = OsVersionScheme.for_os(OS.mikrotik_routeros)
    assert scheme.normalize("7.17") == scheme.normalize("7.17.0")


def test_cisco_smb_firmware_has_four_numbers_and_is_accepted():
    scheme = OsVersionScheme.for_os(OS.cisco_smb)
    for version in ["4.1.7.17", "4.1.7.24", "4.1.6.54", "4.1.3.36", "3.5.2.8"]:
        assert scheme.accepts(version), version
    for junk in ["nonsense", "4.1", "v4.1.7.17", "4.1.7.", "4.1.7.17.1"]:
        assert not scheme.accepts(junk), junk


@pytest.mark.parametrize("os", [OS.cisco_ios, OS.cisco_iosxe])
def test_ios_and_ios_xe_still_refuse_the_four_numbers_of_cisco_smb_firmware(os):
    """IOS and IOS-XE number a release with three, so a four-number version on one of them is a platform picked
    wrongly, not a spelling to accept."""
    assert not OsVersionScheme.for_os(os).accepts("4.1.7.17")


def test_cisco_smb_versions_are_ordered_by_their_numbers_and_not_as_strings():
    scheme = OsVersionScheme.for_os(OS.cisco_smb)
    versions = [scheme.normalize(v) for v in ["4.1.7.24", "4.1.3.36", "4.1.7.9", "3.5.2.8", "4.1.7.17", "4.1.6.54"]]
    assert [str(v) for v in sorted(versions)] == [
        "3.5.2.8",
        "4.1.3.36",
        "4.1.6.54",
        "4.1.7.9",
        "4.1.7.17",
        "4.1.7.24",
    ]


def test_an_asset_can_run_cisco_smb_firmware():
    asset = Asset(
        vendor=Vendor.cisco,
        serial_number="SN1",
        os=OS.cisco_smb,
        hardware_model="C1300-48P-4X",
        os_version="4.1.7.17",
    )
    assert (asset.os, asset.os_version) == (OS.cisco_smb, "4.1.7.17")


def test_nxos_versions_with_a_rebuild_number_are_accepted():
    scheme = OsVersionScheme.for_os(OS.cisco_nxos)
    for version in ["7.0(3)I7(9)", "7.0(3)I7(10)", "7.0(3)I4(1)", "6.0(2)U6(10)"]:
        assert scheme.accepts(version), version
    for junk in ["7.0(3)I7()", "7.0(3)I7(a)", "7.0(3)I7(9", "7.0(3)I7(9)(1)", "7.0(3)(9)", "9.3(8)(2)", "7.0(3)I7 (9)"]:
        assert not scheme.accepts(junk), junk


def test_nxos_versions_without_a_rebuild_number_are_still_accepted():
    scheme = OsVersionScheme.for_os(OS.cisco_nxos)
    for version in ["10.2.5", "9.3(8)", "9.3(12)", "7.0(3)I7", "10.2.5F"]:
        assert scheme.accepts(version), version


def test_the_rebuild_of_an_nxos_train_is_its_build_component():
    scheme = OsVersionScheme.for_os(OS.cisco_nxos)
    rebuilt = scheme.normalize("7.0(3)I7(9)")
    assert (rebuilt.major, rebuilt.minor, rebuilt.patch, rebuilt.qualifier, rebuilt.build) == (7, 0, 3, "I7", 9)
    assert str(rebuilt) == "7.0(3)I7(9)"
    plain = scheme.normalize("9.3(8)")
    assert (plain.major, plain.minor, plain.patch, plain.qualifier, plain.build) == (9, 3, 8, None, None)


def test_nxos_rebuilds_are_ordered_by_their_numbers_and_not_as_strings():
    scheme = OsVersionScheme.for_os(OS.cisco_nxos)
    versions = [scheme.normalize(v) for v in ["9.3(12)", "7.0(3)I7(10)", "7.0(3)I7(9)", "7.0(3)I7", "9.3(8)", "10.2.5"]]
    assert [str(v) for v in sorted(versions)] == [
        "7.0(3)I7",
        "7.0(3)I7(9)",
        "7.0(3)I7(10)",
        "9.3(8)",
        "9.3(12)",
        "10.2.5",
    ]


def test_an_nxos_version_with_a_rebuild_is_not_the_version_of_its_train():
    """A software policy for 7.0(3)I7 does not approve 7.0(3)I7(9): the rebuild is part of what the switch runs."""
    from acex_devkit.models.policy import SoftwarePolicyCreate

    assert SoftwarePolicyCreate.version_key(OS.cisco_nxos, "7.0(3)I7(9)") != SoftwarePolicyCreate.version_key(
        OS.cisco_nxos, "7.0(3)I7"
    )
    assert SoftwarePolicyCreate.version_key(OS.cisco_nxos, "7.0(3)I7(9)") == SoftwarePolicyCreate.version_key(
        OS.cisco_nxos, " 7.0(3)I7(9) "
    )


@pytest.mark.parametrize("os", [OS.cisco_ios, OS.cisco_iosxe])
def test_ios_and_ios_xe_still_refuse_the_rebuild_number_of_an_nxos_train(os):
    """The rebuild number belongs to NX-OS; on IOS and IOS-XE a version like this is a platform picked wrongly."""
    assert not OsVersionScheme.for_os(os).accepts("7.0(3)I7(9)")


def test_an_nxos_asset_can_run_a_train_with_a_rebuild():
    asset = Asset(
        vendor=Vendor.cisco,
        serial_number="SN1",
        os=OS.cisco_nxos,
        hardware_model="N3K-C3048TP-1GE",
        os_version="7.0(3)I7(9)",
    )
    assert (asset.os, asset.os_version) == (OS.cisco_nxos, "7.0(3)I7(9)")


def test_mist_firmware_as_the_dashboard_reports_it_is_accepted():
    scheme = OsVersionScheme.for_os(OS.juniper_mist)
    for version in ["0.15.35064", "0.14.29543", "0.12.27475", "0.5.17456", "0.2.13515", "0.2.13518"]:
        assert scheme.accepts(version), version
    for junk in ["0.2.13515 / 0.2.13518", "22.4R1.10", "0.15", "v0.15.35064"]:
        assert not scheme.accepts(junk), junk


def test_mist_firmware_is_ordered_by_its_numbers_and_not_as_strings():
    scheme = OsVersionScheme.for_os(OS.juniper_mist)
    versions = [scheme.normalize(v) for v in ["0.15.35064", "0.2.13411", "0.12.27475", "0.14.29543"]]
    assert [str(v) for v in sorted(versions)] == ["0.2.13411", "0.12.27475", "0.14.29543", "0.15.35064"]


def test_a_junos_version_is_not_mist_firmware_and_the_other_way_around():
    assert not OsVersionScheme.for_os(OS.juniper_junos).accepts("0.15.35064")
    assert not OsVersionScheme.for_os(OS.juniper_mist).accepts("22.4R1.10")
