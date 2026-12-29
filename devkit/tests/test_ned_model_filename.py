"""A NED the backend has no wheel of is still listed, with no file to hand out."""

from acex_devkit.models.ned import Ned


def test_a_ned_without_a_wheel_has_no_filename():
    ned = Ned(name="cisco-ios-cli", package_name="acex-driver-cisco-ios-cli", version="0.1.2", description="n/a")
    assert ned.filename is None
