"""
Contract between agents/collection-agent and the NED interface of the drivers.

The collector opens a session on a driver (`driver.connect(address, credentials)`), reads the running config and
the neighbors through it, and uploads both through acex_client. These tests run the real Collector against
drivers built on the devkit's NetworkElementDriver with only the device and the ACEX API replaced, so a change
to the driver interface that the agent does not follow fails here instead of on a running stack.
"""

import asyncio
from types import SimpleNamespace

import pytest
from acex_client.auth import NullAuthProvider
from acex_client.exceptions import AcexHTTPError
from acex_client.http import RestClient
from acex_client.resources.neds import Neds
from acex_collection_agent.collector import SUPPORTED_NED_INTERFACES, Collector
from acex_devkit.drivers import NED_INTERFACE, NetworkElementDriver, State, Transport
from acex_devkit.exceptions import (
    AuthenticationFailed,
    ConnectionTimeout,
    DriverException,
    HostUnreachable,
    PrivilegeFailed,
    SshAlgorithmMismatch,
)
from acex_devkit.exceptions import ConnectionError as DeviceConnectionError
from acex_devkit.models.agent_manifest import ManifestTarget
from acex_devkit.models.collection_state import CollectionFailure
from acex_devkit.models.credential import CredentialSecret
from acex_devkit.models.lldp_neighbor import LldpNeighborEntry
from acex_devkit.models.ned import Ned
from acex_driver_cisco_ios_cli.driver import CiscoIOSCLIDriver
from acex_driver_cisco_iosxe_cli.driver import CiscoIOSXECLIDriver
from acex_driver_cisco_iosxe_cli.transport.transport import CiscoIOSXETransport
from acex_driver_juniper_junos_cli.driver import JuniperJunosCLIDriver

CONFIG = "hostname core-1\n!\nend\n"
NEIGHBOR = LldpNeighborEntry(local_interface="Gi1/0/1", remote_device="dist-1", remote_interface="Gi0/1")
LOGIN_SECRETS = {
    1: CredentialSecret(id=1, credential_type="userpass", fields={"username": "admin", "password": "pw"}),
    2: CredentialSecret(id=2, credential_type="privilege_escalation", fields={"password": "enable"}),
}


def make_driver(config=CONFIG, neighbors=(NEIGHBOR,), open_error=None, lldp=True):
    """A driver on the devkit's interface; `seen` records what the collector did to it."""
    seen = SimpleNamespace(address=None, credentials=None, opened=0, closed=0)

    class FakeTransport(Transport[str]):
        async def open(self):
            seen.address, seen.credentials, seen.opened = self.address, self.credentials, seen.opened + 1
            if open_error:
                raise open_error

        async def close(self):
            seen.closed += 1

        async def get_config(self):
            if isinstance(config, Exception):
                raise config
            return config

    class FakeState(State):
        async def get_lldp_neighbors(self, transport):
            if isinstance(neighbors, Exception):
                raise neighbors
            return list(neighbors)

    class FakeDriver(NetworkElementDriver):
        transport_class = FakeTransport
        state_class = FakeState if lldp else None

    return FakeDriver(), seen


class FakeClient:
    """The parts of acex_client.Acex the collector uses, recording what it uploads."""

    def __init__(self, driver, ned_id="FakeDriver", secrets=None, upload_error=None, incompatible=None):
        self.fetched, self.config_uploads, self.neighbor_uploads = [], [], []
        secrets = LOGIN_SECRETS if secrets is None else secrets

        def secret(id):
            self.fetched.append(id)
            if id not in secrets:
                raise RuntimeError(f"no credential {id}")
            return secrets[id]

        def upload_observed(node_id, payload):
            if upload_error:
                raise upload_error
            self.config_uploads.append((node_id, payload.content))

        self.neds = SimpleNamespace(
            get_driver_instance=lambda name: driver if name == ned_id else None, incompatible=incompatible or {}
        )
        self.inventory = SimpleNamespace(
            credentials=SimpleNamespace(secret=secret),
            node_instances=SimpleNamespace(upload_observed=upload_observed),
        )
        self.operations = SimpleNamespace(
            lldp=SimpleNamespace(upload=lambda payload: self.neighbor_uploads.append(payload))
        )


def target(**overrides):
    values = {
        "node_id": 7,
        "hostname": "core-1",
        "target_ip": "10.0.0.7",
        "ned_id": "FakeDriver",
        "credentials": {"userpass": 1, "privilege_escalation": 2, "snmp_community": 3},
    }
    return ManifestTarget(**{**values, **overrides})


def collect(client, *targets):
    return asyncio.run(Collector(client).collect_all(list(targets)))


def test_config_and_neighbors_are_collected_through_a_session():
    driver, seen = make_driver()
    client = FakeClient(driver)

    (result,) = collect(client, target())

    assert result["status"] == "ok"
    assert client.config_uploads == [("7", CONFIG)]
    (upload,) = client.neighbor_uploads
    assert upload.node_instance_id == 7
    assert [n.remote_device for n in upload.neighbors] == ["dist-1"]
    assert (seen.address, seen.opened, seen.closed) == ("10.0.0.7", 1, 1)


def test_the_transport_gets_the_login_credentials_and_nothing_else():
    driver, seen = make_driver()
    client = FakeClient(driver)

    collect(client, target())

    assert {c.credential_type for c in seen.credentials} == {"userpass", "privilege_escalation"}
    assert client.fetched == [1, 2]


def test_an_unchanged_config_is_reported_as_unchanged_and_the_neighbors_still_go_up():
    driver, _ = make_driver()
    client = FakeClient(driver, upload_error=AcexHTTPError(409, "unchanged"))

    (result,) = collect(client, target())

    assert result["status"] == "unchanged"
    assert len(client.neighbor_uploads) == 1


def test_a_driver_without_neighbor_support_still_collects_the_config():
    driver, _ = make_driver(lldp=False)
    client = FakeClient(driver)

    (result,) = collect(client, target())

    assert result["status"] == "ok"
    assert client.neighbor_uploads == []


def test_failing_neighbors_do_not_fail_the_collection():
    driver, _ = make_driver(neighbors=RuntimeError("cdp timed out"))
    client = FakeClient(driver)

    (result,) = collect(client, target())

    assert result["status"] == "ok"
    assert client.neighbor_uploads == []


@pytest.mark.parametrize(
    ("error", "message"),
    [(AuthenticationFailed("denied"), "Authentication failed"), (ConnectionTimeout("slow"), "Connection timed out")],
)
def test_connection_errors_are_reported_per_node(error, message):
    driver, _ = make_driver(open_error=error)
    client = FakeClient(driver)

    (result,) = collect(client, target())

    assert (result["status"], result["message"]) == ("error", message)
    assert client.config_uploads == []


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (AuthenticationFailed("denied"), CollectionFailure.authentication_failed),
        (PrivilegeFailed("no enable"), CollectionFailure.privilege_failed),
        (SshAlgorithmMismatch("no common cipher"), CollectionFailure.ssh_algorithm),
        (ConnectionTimeout("slow"), CollectionFailure.unreachable),
        (HostUnreachable("refused"), CollectionFailure.unreachable),
        (DeviceConnectionError("dropped"), CollectionFailure.unreachable),
        (DriverException("not a connection problem"), CollectionFailure.other),
        (RuntimeError("boom"), CollectionFailure.other),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else value.value,
)
def test_a_failed_node_gets_the_category_its_error_says(error, category):
    driver, _ = make_driver(open_error=error)

    (result,) = collect(FakeClient(driver), target())

    assert result["category"] == category


def test_a_driver_error_without_text_is_reported_by_its_name():
    driver, _ = make_driver(open_error=PrivilegeFailed())

    (result,) = collect(FakeClient(driver), target())

    assert result["message"] == "PrivilegeFailed"


def test_a_cipher_failure_keeps_what_the_driver_said_as_its_message():
    driver, _ = make_driver(open_error=SshAlgorithmMismatch("No SSH algorithm in common with the device: no cipher"))

    (result,) = collect(FakeClient(driver), target())

    assert result["message"] == "No SSH algorithm in common with the device: no cipher"


def test_failures_before_a_connection_have_their_own_categories():
    driver, _ = make_driver(config="")
    client = FakeClient(driver, ned_id="FakeDriver")

    results = collect(
        client,
        target(node_id=1, target_ip=None),
        target(node_id=2, ned_id=None),
        target(node_id=3, ned_id="Missing"),
        target(node_id=4),
    )
    (credentials,) = collect(FakeClient(driver, secrets={}), target(node_id=5))

    assert {r["node_id"]: r["category"] for r in [*results, credentials]} == {
        1: CollectionFailure.no_management_ip,
        2: CollectionFailure.driver_unavailable,
        3: CollectionFailure.driver_unavailable,
        4: CollectionFailure.empty_configuration,
        5: CollectionFailure.no_credentials,
    }


def test_a_config_that_could_not_be_uploaded_is_reported_as_other():
    driver, _ = make_driver()
    client = FakeClient(driver, upload_error=AcexHTTPError(500, "database is down"))

    (result,) = collect(client, target())

    assert (result["status"], result["category"]) == ("error", CollectionFailure.other)


def test_a_collected_node_has_no_category():
    driver, _ = make_driver()

    (result,) = collect(FakeClient(driver), target())

    assert result.get("category") is None


def test_the_session_is_closed_when_the_config_cannot_be_read():
    driver, seen = make_driver(config=RuntimeError("boom"))

    (result,) = collect(FakeClient(driver), target())

    assert (result["status"], result["message"], seen.closed) == ("error", "boom", 1)


def test_an_empty_config_is_an_error_and_uploads_nothing():
    driver, seen = make_driver(config="")
    client = FakeClient(driver)

    (result,) = collect(client, target())

    assert (result["status"], result["message"], seen.closed) == ("error", "Empty config returned", 1)
    assert client.config_uploads == []


def test_a_login_that_cannot_be_fetched_stops_before_connecting():
    driver, seen = make_driver()

    (result,) = collect(FakeClient(driver, secrets={}), target())

    assert (result["status"], result["message"], seen.opened) == ("error", "Failed to fetch credentials", 0)


def test_one_node_failing_does_not_stop_the_others():
    driver, _ = make_driver()
    client = FakeClient(driver)

    results = collect(client, target(node_id=1, target_ip=None), target(node_id=2, ned_id="Missing"), target(node_id=3))

    assert [(r["node_id"], r["message"]) for r in results] == [
        (1, "No management IP"),
        (2, "NED 'Missing' not loaded"),
        (3, "Config uploaded"),
    ]


def test_a_driver_the_collector_cannot_run_is_reported_with_the_reason():
    reason = "Newer v9.0.0 implements NED interface 3, this process runs 2: update this agent or worker"
    client = FakeClient(None, incompatible={"Newer": reason})

    (result,) = collect(client, target(ned_id="Newer"))

    assert (result["status"], result["message"]) == ("error", f"NED 'Newer' not loaded: {reason}")
    assert result["driver_unavailable"] is True


def test_a_node_without_a_driver_costs_no_credentials():
    client = FakeClient(None, incompatible={"Newer": "update this agent or worker"})

    collect(client, *[target(node_id=n, ned_id="Newer") for n in range(1, 4)])

    assert client.fetched == []


def test_a_node_that_fails_for_another_reason_is_not_waiting_for_a_driver():
    driver, _ = make_driver(config="")
    client = FakeClient(driver)

    results = collect(client, target(node_id=1), target(node_id=2, target_ip=None), target(node_id=3, ned_id=None))

    assert [r["status"] for r in results] == ["error", "error", "error"]
    assert not any(r.get("driver_unavailable") for r in results)


def test_a_driver_the_collector_has_is_used_while_the_api_publishes_a_newer_one_it_cannot_run():
    driver, _ = make_driver()
    reason = "FakeDriver v9.0.0 implements NED interface 3, this process runs 2: update this agent or worker"
    client = FakeClient(driver, incompatible={"FakeDriver": reason})

    (result,) = collect(client, target())

    assert result["status"] == "ok"


def test_the_reason_the_real_client_keeps_is_what_the_collector_reports(monkeypatch):
    rest = RestClient("http://unused.invalid/api/v1", NullAuthProvider(), timeout=5.0)
    try:
        neds = Neds(rest, ned_interfaces=SUPPORTED_NED_INTERFACES)
        newer = Ned(
            name="CiscoIOS",
            package_name="acex-driver-cisco-iosxe-cli",
            version="9.0.0",
            description="",
            filename="acex_driver_cisco_iosxe_cli-9.0.0-py3-none-any.whl",
            interface_version=NED_INTERFACE + 1,
        )
        monkeypatch.setattr(Neds, "query", lambda self: [newer])
        monkeypatch.setattr("acex_client.resources.neds.importlib.metadata.entry_points", lambda group: [])

        assert neds.get_missing() == []
        (result,) = collect(SimpleNamespace(neds=neds), target(ned_id="CiscoIOS"))
    finally:
        rest.close()

    runs = ", ".join(str(number) for number in sorted(SUPPORTED_NED_INTERFACES))
    assert result["driver_unavailable"] is True
    assert result["message"] == (
        f"NED 'CiscoIOS' not loaded: CiscoIOS v9.0.0 implements NED interface {NED_INTERFACE + 1}, "
        f"this process runs {runs}: update this agent or worker"
    )


def test_the_collector_runs_the_interface_devkit_defines():
    assert NED_INTERFACE in SUPPORTED_NED_INTERFACES, (
        f"devkit defines NED interface {NED_INTERFACE}: make the collector run it and add it to "
        "SUPPORTED_NED_INTERFACES, otherwise agents install no driver"
    )


@pytest.mark.parametrize(
    "driver", [CiscoIOSXECLIDriver, CiscoIOSCLIDriver, JuniperJunosCLIDriver], ids=["cisco", "cisco-classic", "junos"]
)
def test_the_real_drivers_declare_an_interface_the_collector_runs(driver):
    declared = vars(driver).get("interface_version")

    assert type(declared) is int, (
        f"{driver.__name__} declares no NED interface: set interface_version in its class body"
    )
    assert declared in SUPPORTED_NED_INTERFACES, (
        f"{driver.__name__} declares NED interface {declared} and the collector runs "
        f"{sorted(SUPPORTED_NED_INTERFACES)}: port the driver, or make the collector run that interface"
    )
    assert declared <= NED_INTERFACE


def test_the_driver_that_uses_the_action_list_declares_the_interface_that_has_it():
    # Its actions import the params of devkit's action list, which came with interface 3: a process of
    # interface 2 cannot load the module, so the number must not say that it can.
    assert vars(CiscoIOSXECLIDriver)["interface_version"] == 3


def test_a_process_from_before_the_action_list_does_not_install_the_cisco_ios_cli_driver(monkeypatch):
    rest = RestClient("http://unused.invalid/api/v1", NullAuthProvider(), timeout=5.0)
    try:
        older_process = Neds(rest, ned_interfaces=[2])
        published = Ned(
            name="cisco-iosxe-cli",
            package_name="acex-driver-cisco-iosxe-cli",
            version="6.0.0",
            description="",
            filename="acex_driver_cisco_iosxe_cli-6.0.0-py3-none-any.whl",
            interface_version=vars(CiscoIOSXECLIDriver)["interface_version"],
        )
        monkeypatch.setattr(Neds, "query", lambda self: [published])
        monkeypatch.setattr("acex_client.resources.neds.importlib.metadata.entry_points", lambda group: [])

        assert older_process.get_missing() == []
        assert older_process.incompatible == {
            "cisco-iosxe-cli": (
                "cisco-iosxe-cli v6.0.0 implements NED interface 3, this process runs 2: update this agent or worker"
            )
        }
    finally:
        rest.close()


class OfflineIOSTransport(CiscoIOSXETransport):
    """The real Cisco transport without the SSH session: the device's answers are canned."""

    async def open(self):
        self.credential("userpass")

    async def close(self):
        pass

    async def get_config(self):
        return CONFIG

    async def execute(self, request):
        lldp = "-" * 30 + "\nLocal Intf: Gi1/0/1\nPort id: Gi0/1\nSystem Name: dist-1\n"
        return [lldp if "lldp" in command else "% CDP is not enabled" for command in request]


class OfflineIOSDriver(CiscoIOSXECLIDriver):
    transport_class = OfflineIOSTransport


def test_the_real_cisco_driver_is_collected_through_its_own_state():
    client = FakeClient(OfflineIOSDriver(), ned_id="cisco-iosxe-cli")

    (result,) = collect(client, target(ned_id="cisco-iosxe-cli"))

    assert result["status"] == "ok"
    assert client.config_uploads == [("7", CONFIG)]
    (upload,) = client.neighbor_uploads
    assert [(n.local_interface, n.remote_device, n.discovery_protocol) for n in upload.neighbors] == [
        ("Gi1/0/1", "dist-1", "lldp")
    ]
