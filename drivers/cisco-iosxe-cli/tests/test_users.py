"""A local user's line, rendered as a rollback writes it: without the secret it cannot write."""

from types import SimpleNamespace

from acex_devkit.configdiffer import ConfigDiffer
from acex_driver_cisco_iosxe_cli.driver import CiscoIOSXECLIDriver

DRIVER = CiscoIOSXECLIDriver()
NODE = SimpleNamespace(
    id=3,
    logical_node_id=7,
    asset=SimpleNamespace(ned_id="x", type="asset", hardware_model="Catalyst 9300-48P", assets=[]),
    credentials=[],
    logical_node=SimpleNamespace(hostname="h"),
)
USER = ("system", "aaa", "authentication", "users", "labtest")


def parsed(text: str):
    return DRIVER.parse(DRIVER.mask(DRIVER.normalize(text)), NODE).configuration


def test_the_driver_says_a_user_keeps_its_password_when_the_line_leaves_it_out():
    assert "authenticationUser" in DRIVER.keeps_omitted_secret


def test_a_users_line_is_written_without_its_password_when_the_hash_is_left_out():
    diff = ConfigDiffer().diff(
        desired_config=parsed("username labtest privilege 1 secret 9 $9$abc\n"),
        observed_config=parsed("username labtest privilege 15 secret 9 $9$def\n"),
    )
    assert DRIVER.render_patch(diff, NODE).payload == "username labtest privilege 1 secret 9 <REDACTED>"

    ConfigDiffer().flatten(diff.desired)[USER].password_hashed = None

    assert DRIVER.render_patch(diff, NODE).payload == "username labtest privilege 1"
