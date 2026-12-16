"""Patch handlers: render reads the node live, diffs it within the job's path against the desired configuration
and reports the patch masked with a hash; apply sends the patch only if it still hashes as planned, then reads
the node again to verify. Every read is uploaded as the node's observed configuration."""

from __future__ import annotations

import hashlib
import re
from types import SimpleNamespace

import pytest
from acex_devkit.configdiffer import ConfigDiffer
from acex_devkit.configdiffer.diff import ComponentDiffOp
from acex_devkit.drivers.example_ned import ExampleCodec
from acex_devkit.exceptions import PrivilegeFailed
from acex_devkit.models.codec_result import RenderMetadata, RenderResult
from acex_devkit.models.composed_configuration import ComposedConfiguration, Ntp, NtpServer, System, SystemConfig
from acex_devkit.models.job import JobResponse
from acex_worker.handlers import execute
from acex_worker.handlers.patch import DIFF_LINES, HandlePatchApply, HandlePatchRender, text_diff

PATCH = "hostname new\n"


def job(job_type: str, **data) -> JobResponse:
    return JobResponse.model_validate(
        {
            "id": 9,
            "type": job_type,
            "data": {"node_id": 3, **data},
            "state": "running",
            "created_by": "alice",
            "created_at": "2026-10-28T00:00:00Z",
        }
    )


class FakeSession:
    def __init__(self, device: FakeDevice):
        self.device = device

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc) -> None:
        pass

    async def get_config(self) -> str:
        self.device.reads += 1
        if self.device.reads > self.device.readable:
            raise ConnectionError("the connection was lost")
        return self.device.running

    async def apply(self, payload: str) -> str:
        self.device.applied.append(payload)
        refusal = self.device.refuses.pop(0) if self.device.refuses else None
        if refusal != "drops" and not self.device.ignores:
            self.device.running = self.take(self.device.running, payload)
            if self.device.after_apply:
                self.device.running = self.device.after_apply(self.device.running)
        if refusal:
            raise PrivilegeFailed("Login accepted, but the device's command authorization refused command 1 of 2")
        return "ok, secret abc"

    @staticmethod
    def take(running: str, payload: str) -> str:
        """The configuration after the commands: one that sets a thing replaces it where it stands, `no` removes."""
        lines = running.splitlines()
        for command in payload.splitlines():
            if command.startswith("no "):
                lines = [line for line in lines if line != command[3:]]
                continue
            key = next((k for k in ("hostname", "enable secret", "location") if command.startswith(k)), command)
            at = next((i for i, line in enumerate(lines) if line.startswith(key)), None)
            lines = [*lines, command] if at is None else [*lines[:at], command, *lines[at + 1 :]]
        return "".join(f"{line}\n" for line in lines)


class LineCodec(ExampleCodec):
    """Also writes a location and ntp servers, and a secret on request, one device line to a component."""

    writes_secret = False

    def render(self, config, node):
        system = config.system
        where = f" location {system.config.location.value}" if system.config.location else ""
        servers = [f"ntp server {address}" for address in system.ntp.servers]
        return RenderResult(payload="\n".join([f"hostname {system.config.hostname.value}{where}", *servers]))

    def render_patch(self, diff, node):
        lines, left_out = [], []
        for change in diff.get_all_changes():
            removed = change.op == ComponentDiffOp.REMOVE
            if change.path == ["system", "config"] and not removed and change.after.hostname:
                where = f" location {change.after.location.value}" if change.after.location else ""
                lines.append(f"hostname {change.after.hostname.value}{where}")
                lines += ["enable secret new"] if self.writes_secret else []
            elif change.path[:3] == ["system", "ntp", "servers"]:
                lines.append(
                    f"no ntp server {change.before.address.value}" if removed else f"ntp server {change.component_name}"
                )
            else:
                left_out.append(change.path)
        return RenderResult(payload="\n".join(lines), metadata=RenderMetadata(unrendered=left_out))


class FakeDevice:
    """A node running the example NED's syntax, which knows hostnames only."""

    def __init__(self, running: str = "hostname old\nenable secret abc\n", ignores: bool = False, codec=None):
        self.running = running
        self.ignores = ignores
        self.applied: list[str] = []
        #: What each next apply does: "applies" takes the lines and then refuses, "drops" refuses without taking any.
        self.refuses: list[str] = []
        #: What else the node does when it takes a patch, for a configuration the example NED cannot write.
        self.after_apply = None
        self.reads = 0
        self.readable = 99
        self.codec = codec or ExampleCodec()
        #: Whole-configuration renders, which a push involving no secret never needs, and a way for one to fail.
        self.renders = 0
        self.render_error = False

    def session(self, node, credentials) -> FakeSession:
        return FakeSession(self)

    def normalize(self, raw: str) -> str:
        return raw

    def mask(self, raw: str) -> str:
        """Ends any text with one newline, as a normalizer's mask does."""
        masked = re.sub(r"(ntp server )key-\S+", r"\1<REDACTED>", self.codec.mask(raw))  # a server named like a key
        return masked.rstrip("\n") + "\n" if masked else masked

    def parse(self, raw: str, node):
        parsed = self.codec.parse(raw, node)
        servers = {a: NtpServer(address=a) for a in re.findall(r"^ntp server (\S+)", raw, re.MULTILINE)}
        parsed.configuration.system.ntp = Ntp(servers=servers)
        location = re.search(r"^(?:hostname \S+ )?location (\S+)", raw, re.MULTILINE)
        if location:
            hostname = parsed.configuration.system.config.hostname
            parsed.configuration.system.config = SystemConfig(hostname=hostname, location=location.group(1))
        return parsed

    def render_patch(self, diff, node):
        return self.codec.render_patch(diff, node)

    def render(self, config, node):
        self.renders += 1
        if self.render_error:
            raise RuntimeError("the configuration cannot be rendered")
        return self.codec.render(config, node)


class FakeClient:
    def __init__(self, desired: ComposedConfiguration):
        self.uploads: list[str] = []
        node = SimpleNamespace(id=3, logical_node_id=7, asset=SimpleNamespace(ned_id="Example"), credentials=[])
        self.inventory = SimpleNamespace(
            node_instances=SimpleNamespace(
                get=lambda node_id: node, upload_observed=lambda id, payload: self.uploads.append(payload.content)
            ),
            logical_nodes=SimpleNamespace(configuration=lambda *, id: SimpleNamespace(configuration=desired)),
            credentials=SimpleNamespace(secret=lambda *, id: None),
        )


def desired(hostname: str = "new", ntp: list[str] = ()) -> ComposedConfiguration:
    servers = {address: NtpServer(address=address) for address in ntp}
    return ComposedConfiguration(system=System(config=SystemConfig(hostname=hostname), ntp=Ntp(servers=servers)))


@pytest.fixture
def device(monkeypatch) -> FakeDevice:
    device = FakeDevice()
    monkeypatch.setattr(execute, "load_ned", lambda client, name: device)
    return device


def render(client: FakeClient, *paths: str, prune: bool = False) -> dict:
    response = HandlePatchRender().handle_hook(
        client, job("acex.operations.patch.render", paths=list(paths), prune=prune)
    )
    assert response.success, response.error
    return response.result


def apply(client: FakeClient, patch_hash: str, rollback: bool = False, prune: bool = False) -> dict:
    data = {"plan_id": 5, "patch_hash": patch_hash, "paths": [], "prune": prune, "rollback_on_failure": rollback}
    response = HandlePatchApply().handle_hook(client, job("acex.operations.patch.apply", **data))
    assert response.success, response.error
    return response.result


def apply_failing(client: FakeClient, patch_hash: str, rollback: bool = True, prune: bool = False):
    """The response of an apply that does not succeed."""
    data = {"plan_id": 5, "patch_hash": patch_hash, "paths": [], "prune": prune, "rollback_on_failure": rollback}
    response = HandlePatchApply().handle_hook(client, job("acex.operations.patch.apply", **data))
    assert not response.success
    return response


def test_render_reports_the_patch_its_hash_and_what_changes(device):
    client = FakeClient(desired())

    result = render(client)

    assert result["patch"] == PATCH
    assert result["patch_hash"] == hashlib.sha256(PATCH.encode()).hexdigest()
    assert result["changes"] == [{"op": "change", "path": "system.config", "attributes": ["hostname"]}]
    assert result["in_sync"] is False
    assert client.uploads == ["hostname old\nenable secret abc\n"]
    assert device.applied == []


def test_render_in_sync_has_no_patch(device):
    result = render(FakeClient(desired("old")))

    assert (result["patch"], result["patch_hash"], result["in_sync"]) == ("", None, True)


def test_render_reaches_only_its_path(device):
    assert render(FakeClient(desired()), "system.ntp")["in_sync"] is True


def test_what_the_ned_cannot_write_is_left_out_and_listed(device):
    result = render(FakeClient(desired(ntp=["10.0.0.1"])))

    assert result["patch"] == PATCH
    assert result["unrendered"] == [{"op": "add", "path": "system.ntp.servers.10.0.0.1", "attributes": []}]


def test_a_node_with_only_what_its_ned_cannot_write_has_no_patch_and_is_not_in_sync(device):
    result = render(FakeClient(desired(ntp=["10.0.0.1"])), "system.ntp")

    assert (result["patch"], result["patch_hash"], result["in_sync"]) == ("", None, False)


def test_apply_verifies_only_what_the_ned_can_write(device):
    client = FakeClient(desired(ntp=["10.0.0.1"]))

    result = apply(client, render(client)["patch_hash"])

    assert (result["outcome"], result["changes"]) == ("applied", [])
    assert [c["path"] for c in result["unrendered"]] == ["system.ntp.servers.10.0.0.1"]


def test_apply_sends_the_planned_patch_and_verifies_it(device):
    client = FakeClient(desired())

    result = apply(client, render(client)["patch_hash"])

    assert device.applied == [PATCH]
    assert result == {
        "outcome": "applied",
        "patch": PATCH,
        "output": "ok, secret <REDACTED>\n",
        "changes": [],
        "unrendered": [],
        "diff": "",
    }
    assert client.uploads[-1] == "hostname new\nenable secret abc\n"


def test_apply_sends_nothing_when_the_patch_changed_since_the_plan(device):
    planned = render(FakeClient(desired()))["patch_hash"]

    result = apply(FakeClient(desired("newer")), planned)

    assert device.applied == []
    assert result["outcome"] == "changed"
    assert result["changes"] == [{"op": "change", "path": "system.config", "attributes": ["hostname"]}]


def test_apply_reports_what_still_differs_after_the_patch(device):
    device.ignores = True
    client = FakeClient(desired())

    result = apply(client, render(client)["patch_hash"])

    assert device.applied == [PATCH]
    assert result["outcome"] == "residual"
    assert result["changes"] == [{"op": "change", "path": "system.config", "attributes": ["hostname"]}]


def test_a_failed_push_is_put_back_when_the_job_asks_for_it(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.applied == [PATCH, "hostname old\n"]
    assert device.running == "hostname old\nenable secret abc\n"
    assert response.error.startswith("PrivilegeFailed: Login accepted")
    assert response.error.endswith("The push was rolled back.")
    assert response.error_category == "privilege_failed"
    assert response.result == {
        "outcome": "rolled_back",
        "patch": "hostname old\n",
        "output": "ok, secret <REDACTED>\n",
        "changes": [],
        "unrendered": [],
        "diff": "",
    }
    assert client.uploads[-1] == "hostname old\nenable secret abc\n"


def test_a_failed_push_is_left_as_it_is_unless_the_job_asks(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned, rollback=False)

    assert device.applied == [PATCH]
    assert device.running.startswith("hostname new")
    assert response.result is None
    assert (
        response.error
        == "PrivilegeFailed: Login accepted, but the device's command authorization refused command 1 of 2"
    )


def test_a_push_that_took_nothing_has_nothing_to_roll_back(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["drops"]

    response = apply_failing(client, planned)

    assert device.applied == [PATCH]
    assert (response.result["outcome"], response.result["patch"]) == ("rolled_back", "")


def test_a_rollback_the_node_refuses_too_says_the_node_may_be_partly_configured(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies", "drops"]

    response = apply_failing(client, planned)

    assert device.applied == [PATCH, "hostname old\n"]
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["patch"] == "hostname old\n"
    assert "The rollback failed: Login accepted" in response.error
    assert response.error.endswith("The node may be partly configured.")
    assert response.error_category == "privilege_failed"


def test_a_rollback_that_cannot_be_rendered_never_claims_the_node_is_back(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    def broken(running: str) -> str:
        device.codec.render_patch = lambda diff, node: (_ for _ in ()).throw(RuntimeError("no syntax for this"))
        return running

    device.after_apply = broken

    response = apply_failing(client, planned)

    assert device.applied == [PATCH]  # nothing was sent to undo it
    assert response.result["outcome"] == "rollback_incomplete"
    assert "The rollback failed: no syntax for this" in response.error
    assert response.error.endswith("The node may be partly configured.")
    assert response.error_category == "privilege_failed"


def test_a_node_that_cannot_be_read_after_the_failure_is_reported_as_unknown(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]
    device.readable = device.reads + 1

    response = apply_failing(client, planned)

    assert device.applied == [PATCH]
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["changes"] == []
    assert "The rollback failed: the connection was lost" in response.error


def lines_device(monkeypatch, running: str, **codec) -> FakeDevice:
    device = FakeDevice(running, codec=LineCodec())
    for name, value in codec.items():
        setattr(device.codec, name, value)
    monkeypatch.setattr(execute, "load_ned", lambda client, name: device)
    return device


def test_a_rollback_removes_what_the_push_added(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    client = FakeClient(desired("old", ntp=["10.0.0.1"]))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.applied == ["ntp server 10.0.0.1", "no ntp server 10.0.0.1"]
    assert device.running == "hostname old\n"
    assert (response.result["outcome"], response.result["patch"]) == ("rolled_back", "no ntp server 10.0.0.1\n")
    assert response.result["diff"] == ""


def test_a_rollback_stays_within_what_the_push_touched_and_does_not_claim_more(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    device.after_apply = lambda running: running if "10.0.0.9" in running else running + "ntp server 10.0.0.9\n"
    client = FakeClient(desired("new"))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.applied == ["hostname new", "hostname old"]
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["changes"] == []
    assert response.error.endswith("The node does not read as before the push.")
    assert response.result["diff"].splitlines()[-1] == "+ntp server 10.0.0.9"


def test_something_the_push_set_that_the_differ_cannot_see_is_not_rolled_back_or_claimed(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    device.after_apply = lambda running: running if "location lab" in running else running + "location lab\n"
    client = FakeClient(desired("new"))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.running == "hostname old\nlocation lab\n"
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["changes"] == []
    assert response.result["diff"] == "@@ -1 +1,2 @@\n hostname old\n+location lab"


def test_a_change_whose_line_carries_a_masked_secret_is_held_back_whole(monkeypatch):
    """What the check before the push would have stopped, if the node changed in between."""
    monkeypatch.setattr(HandlePatchApply, "irreversible", lambda self, driver, rendered: [])
    device = lines_device(monkeypatch, "hostname old location <REDACTED>\n")
    client = FakeClient(desired("new"))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.applied == ["hostname new"]
    assert response.result["outcome"] == "rollback_incomplete"
    held = response.result["unrendered"]
    assert [(c["op"], c["path"], sorted(c["attributes"])) for c in held] == [
        ("change", "system.config", ["hostname", "location"])
    ]
    assert "A secret cannot be restored or checked." in response.error


def test_a_removal_that_names_a_masked_value_is_held_back(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    handler = HandlePatchApply()
    handler.node = SimpleNamespace(id=3)
    diff = ConfigDiffer().diff(
        desired_config=desired("old"), observed_config=desired("old", ntp=["<REDACTED>", "10.0.0.1"])
    )

    writable, held = handler.without_secrets(device, diff.scoped([], prune=True))

    assert [c.component_name for c in held] == ["<REDACTED>"]
    assert [c.component_name for c in writable.get_all_changes()] == ["10.0.0.1"]


def test_a_push_that_wrote_a_secret_is_never_reported_as_rolled_back(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nenable secret abc\n", writes_secret=True)
    client = FakeClient(desired("new"))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.running == "hostname old\nenable secret new\n"
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.error.endswith("A secret cannot be restored or checked.")


def refused_before_sending(response, device):
    assert response["outcome"] == "irreversible"
    assert (device.applied, response["patch"]) == ([], "")


def test_a_push_that_removes_what_a_rollback_could_not_put_back_is_not_sent_when_a_rollback_is_asked_for(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nntp server <REDACTED>\n")
    client = FakeClient(desired("old"))
    plan = render(client, prune=True)

    response = apply(client, plan["patch_hash"], rollback=True, prune=True)

    refused_before_sending(response, device)
    assert response["changes"] == [{"op": "remove", "path": "system.ntp.servers.<REDACTED>", "attributes": []}]
    assert plan["irreversible"] == response["changes"]


def test_the_same_push_is_sent_when_no_rollback_is_asked_for(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nntp server <REDACTED>\n")
    client = FakeClient(desired("old"))

    result = apply(client, render(client, prune=True)["patch_hash"], prune=True)

    assert device.applied == ["no ntp server <REDACTED>"]
    assert result["outcome"] != "irreversible"


def test_a_push_that_changes_a_line_with_a_masked_secret_on_it_is_not_sent_when_a_rollback_is_asked_for(monkeypatch):
    device = lines_device(monkeypatch, "hostname old location <REDACTED>\n")
    client = FakeClient(desired("new"))

    response = apply(client, render(client)["patch_hash"], rollback=True)

    refused_before_sending(response, device)
    assert [(c["op"], c["path"]) for c in response["changes"]] == [("change", "system.config")]


def test_what_reads_under_another_name_once_masked_cannot_be_taken_out_again(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    client = FakeClient(desired("old", ntp=["key-abc"]))

    response = apply(client, render(client)["patch_hash"], rollback=True)

    refused_before_sending(response, device)
    assert response["changes"] == [{"op": "add", "path": "system.ntp.servers.key-abc", "attributes": []}]


def test_a_push_with_no_secret_in_it_never_renders_the_whole_configuration(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    client = FakeClient(desired("new", ntp=["10.0.0.1"]))
    plan = render(client)

    result = apply(client, plan["patch_hash"], rollback=True)

    assert (device.renders, plan["irreversible"], result["outcome"]) == (0, [], "applied")


def counting_patches(device: FakeDevice) -> list[int]:
    """A list that gets an item each time the device's codec renders a patch."""
    calls, original = [], device.codec.render_patch
    device.codec.render_patch = lambda diff, node: (calls.append(1), original(diff, node))[1]
    return calls


def test_the_check_names_exactly_the_changes_that_write_a_secret_among_many(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    servers = ["10.0.0.1", "key-a", "10.0.0.2", "10.0.0.3", "10.0.0.4", "key-b", "10.0.0.5"]

    plan = render(FakeClient(desired("new", ntp=servers)))

    assert {change["path"] for change in plan["irreversible"]} == {
        "system.ntp.servers.key-a",
        "system.ntp.servers.key-b",
    }
    assert device.applied == []


def test_a_plan_with_no_secret_in_it_is_checked_in_one_render_not_one_for_each_change(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    calls = counting_patches(device)
    servers = [f"10.0.1.{i}" for i in range(30)]

    plan = render(FakeClient(desired("new", ntp=servers)))

    assert (plan["irreversible"], len(calls)) == ([], 2)  # the patch itself, and the check


def test_a_push_that_cannot_be_checked_is_not_sent_when_a_rollback_is_asked_for(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nntp server <REDACTED>\n")
    client = FakeClient(desired("old"))
    plan = render(client, prune=True)
    device.render_error = True

    response = apply_failing(client, plan["patch_hash"], prune=True)

    assert device.applied == []
    assert response.error == (
        "The push was not sent: could not check that a rollback can undo it (the configuration cannot be rendered)"
    )


def test_a_plan_is_made_even_when_whether_it_can_be_rolled_back_cannot_be_checked(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nntp server <REDACTED>\n")
    device.render_error = True

    plan = render(FakeClient(desired("old")), prune=True)

    assert plan["patch"] == "no ntp server <REDACTED>\n" and plan["irreversible"] == []


def test_a_text_diff_has_no_file_header_and_is_cut_off_after_a_few_lines():
    assert text_diff("a\nb\n", "a\nb\n") == ""
    assert text_diff("a\nb\n", "a\nc\n").splitlines() == ["@@ -1,2 +1,2 @@", " a", "-b", "+c"]

    long = text_diff("", "".join(f"line {n}\n" for n in range(100))).splitlines()

    assert len(long) == DIFF_LINES + 1
    assert long[0] == "@@ -0,0 +1,100 @@"
    assert long[-1] == f"... {101 - DIFF_LINES} more lines"
