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
OLD = "hostname old\nenable secret abc\n"


def stored(device, text: str = OLD) -> str:
    """The hash the backend keeps what the node read as under."""
    return hashlib.md5(device.mask(text).encode()).hexdigest()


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
    leaks = False  # writes a masked location whatever the component holds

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
                where = " location <REDACTED>" if self.leaks else where
                lines.append(f"hostname {change.after.hostname.value}{where}")
                lines += ["enable secret new"] if self.writes_secret else []
            elif change.path[:3] == ["system", "ntp", "servers"]:
                key = (
                    f" key {change.after.source_interface.value}"
                    if not removed and change.after.source_interface
                    else ""
                )
                lines.append(
                    f"no ntp server {change.before.address.value}"
                    if removed
                    else f"ntp server {change.after.address.value}{key}"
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
        #: What a driver declares: the components whose line the node amends when a secret is left out of it.
        self.keeps_omitted_secret = frozenset()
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
        #: The configurations stored for the node, by id.
        self.stored: dict[int, str] = {}
        node = SimpleNamespace(id=3, logical_node_id=7, asset=SimpleNamespace(ned_id="Example"), credentials=[])
        self.inventory = SimpleNamespace(
            node_instances=SimpleNamespace(
                get=lambda node_id: node,
                upload_observed=lambda id, payload: self.uploads.append(payload.content),
                get_observed=lambda node_id, config_id: (
                    SimpleNamespace(content=self.stored[config_id]) if config_id in self.stored else None
                ),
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
        "before": stored(device),
        "touched": ["system.config"],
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
        "before": stored(device),
        "touched": ["system.config"],
    }
    assert client.uploads[-1] == "hostname old\nenable secret abc\n"


def test_a_failed_push_is_left_as_it_is_unless_the_job_asks(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned, rollback=False)

    assert device.applied == [PATCH]
    assert device.running.startswith("hostname new")
    assert response.result == {
        "outcome": "failed",
        "patch": PATCH,
        "output": "",
        "changes": [],
        "unrendered": [],
        "diff": "",
        "before": stored(device, OLD),
        "touched": ["system.config"],
    }
    assert (
        response.error
        == "PrivilegeFailed: Login accepted, but the device's command authorization refused command 1 of 2"
    )
    assert response.error_category == "privilege_failed"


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


@pytest.mark.parametrize(
    ("running", "intent", "prune", "refused"),
    [
        ("hostname old\nntp server <REDACTED>\n", desired("old"), True, ("remove", "system.ntp.servers.<REDACTED>")),
        ("hostname old location <REDACTED>\n", desired("new"), False, ("change", "system.config")),
        ("hostname old\n", desired("old", ntp=["key-abc"]), False, ("add", "system.ntp.servers.key-abc")),
    ],
    ids=[
        "removes what reads masked",
        "changes a line with a secret on it",
        "adds what reads as another name once masked",
    ],
)
def test_a_push_a_rollback_could_not_undo_is_not_sent_when_a_rollback_is_asked_for(
    monkeypatch, running, intent, prune, refused
):
    device = lines_device(monkeypatch, running)
    client = FakeClient(intent)
    plan = render(client, prune=prune)

    response = apply(client, plan["patch_hash"], rollback=True, prune=prune)

    refused_before_sending(response, device)
    assert [(c["op"], c["path"]) for c in response["changes"]] == [refused]
    assert plan["irreversible"] == response["changes"]


def test_the_same_push_is_sent_when_no_rollback_is_asked_for(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\nntp server <REDACTED>\n")
    client = FakeClient(desired("old"))

    result = apply(client, render(client, prune=True)["patch_hash"], prune=True)

    assert device.applied == ["no ntp server <REDACTED>"]
    assert result["outcome"] != "irreversible"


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
    assert device.renders == 0  # the whole configuration is never rendered for it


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

    assert plan["patch"] == "no ntp server <REDACTED>\n"
    assert [c["path"] for c in plan["irreversible"]] == ["system.ntp.servers.<REDACTED>"]  # it counts as not undoable


def test_a_text_diff_has_no_file_header_and_is_cut_off_after_a_few_lines():
    assert text_diff("a\nb\n", "a\nb\n") == ""
    assert text_diff("a\nb\n", "a\nc\n").splitlines() == ["@@ -1,2 +1,2 @@", " a", "-b", "+c"]

    long = text_diff("", "".join(f"line {n}\n" for n in range(100))).splitlines()

    assert len(long) == DIFF_LINES + 1
    assert long[0] == "@@ -0,0 +1,100 @@"
    assert long[-1] == f"... {101 - DIFF_LINES} more lines"


RESTORE_ID = 11


def restoring(monkeypatch, running: str, stored: str, **codec) -> tuple[FakeDevice, FakeClient]:
    """A node as it is now and a client holding the configuration to put it back to. The intent is another one."""
    device = lines_device(monkeypatch, running, **codec)
    client = FakeClient(desired("not-this"))
    client.stored[RESTORE_ID] = stored
    return device, client


def restore_data(**data) -> dict:
    return {"restore_to": RESTORE_ID, "paths": [], "prune": True, **data}


def restore_render(client: FakeClient, **data) -> dict:
    response = HandlePatchRender().handle_hook(client, job("acex.operations.patch.render", **restore_data(**data)))
    assert response.success, response.error
    return response.result


def restore_apply(client: FakeClient, patch_hash: str | None, rollback: bool = False, **data):
    data = {"plan_id": 5, "patch_hash": patch_hash, "rollback_on_failure": rollback, **restore_data(**data)}
    return HandlePatchApply().handle_hook(client, job("acex.operations.patch.apply", **data))


def test_a_restore_plans_the_patch_back_to_the_stored_configuration_not_the_intent(monkeypatch):
    _, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")

    result = restore_render(client)

    assert result["patch"] == "no ntp server 10.0.0.1\n"
    assert result["patch_hash"] == HandlePatchRender.digest("no ntp server 10.0.0.1")
    assert [(c["op"], c["path"]) for c in result["changes"]] == [("remove", "system.ntp.servers.10.0.0.1")]
    assert (result["unrendered"], result["irreversible"]) == ([], [])


def test_a_restore_is_applied_and_the_node_reads_as_before(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    planned = restore_render(client)["patch_hash"]

    response = restore_apply(client, planned)

    assert response.success, response.error
    assert device.applied == ["no ntp server 10.0.0.1"]
    assert device.running == "hostname old\n"
    assert response.result["outcome"] == "rolled_back"
    assert (response.result["changes"], response.result["unrendered"], response.result["diff"]) == ([], [], "")
    assert response.result["before"] == stored(device, "hostname old\nntp server 10.0.0.1\n")


def test_a_restore_that_leaves_something_outside_its_paths_says_so_and_shows_it(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    device.after_apply = lambda running: running + "location lab\n"
    planned = restore_render(client, paths=["system.ntp"])["patch_hash"]

    response = restore_apply(client, planned, paths=["system.ntp"])

    assert response.success, response.error
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["changes"] == []
    assert response.result["diff"] == "@@ -1 +1,2 @@\n hostname old\n+location lab"


def test_a_restore_never_writes_a_masked_secret_and_lists_what_it_held_back(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\n", "hostname old location <REDACTED>\n")

    result = restore_render(client)

    assert (result["patch"], result["patch_hash"]) == ("", None)
    assert [(c["op"], c["path"]) for c in result["unrendered"]] == [("change", "system.config")]
    assert device.applied == []


AMENDS = frozenset({"SystemConfig"})
NTP = frozenset({"NtpServer"})


def keeping(device: FakeDevice) -> None:
    """The node keeps a location when a hostname line without one is written, as a device keeps a user's password."""
    device.keeps_omitted_secret = AMENDS
    device.after_apply = lambda running: running.replace("hostname old\n", "hostname old location <REDACTED>\n")


def test_a_restore_writes_what_else_changed_in_a_component_whose_secret_it_cannot_write(monkeypatch):
    device, client = restoring(monkeypatch, "hostname new location <REDACTED>\n", "hostname old location <REDACTED>\n")
    keeping(device)

    planned = restore_render(client)

    assert planned["patch"] == "hostname old\n"
    assert [(c["op"], c["path"], c["attributes"]) for c in planned["changes"]] == [
        ("change", "system.config", ["hostname"])
    ]
    behind = [("change", "system.config", ["location"])]
    assert [(c["op"], c["path"], c["attributes"]) for c in planned["unrendered"]] == behind

    response = restore_apply(client, planned["patch_hash"])

    assert response.success, response.error
    assert device.applied == ["hostname old"]
    assert "<REDACTED>" not in device.applied[0]
    assert device.running == "hostname old location <REDACTED>\n"  # it reads as the stored configuration
    assert response.result["outcome"] == "rollback_incomplete"  # but the secret itself was neither put back nor checked
    assert (response.result["changes"], response.result["diff"]) == ([], "")
    assert [(c["op"], c["path"], c["attributes"]) for c in response.result["unrendered"]] == behind


def test_a_component_written_around_is_listed_once_and_not_again_as_what_the_run_could_not_undo(monkeypatch):
    device, client = restoring(monkeypatch, "hostname new location <REDACTED>\n", "hostname old location <REDACTED>\n")
    keeping(device)
    run_said = {"op": "change", "path": "system.config", "attributes": ["hostname", "location"]}

    planned = restore_render(client, unrestorable=[run_said])

    assert planned["patch"] == "hostname old\n"
    assert [(c["path"], c["attributes"]) for c in planned["unrendered"]] == [("system.config", ["location"])]


@pytest.mark.parametrize(
    ("running", "stored", "keeps", "codec", "held"),
    [
        (
            "hostname new location <REDACTED>\n",
            "hostname old location <REDACTED>\n",
            frozenset(),
            {},
            ("change", "system.config", ["hostname"]),
        ),
        (
            "hostname old location lab\n",
            "hostname old location <REDACTED>\n",
            AMENDS,
            {},
            ("change", "system.config", ["location"]),
        ),
        (
            "hostname new location <REDACTED>\n",
            "hostname old location <REDACTED>\n",
            AMENDS,
            {"leaks": True},
            ("change", "system.config", ["hostname"]),
        ),
        (
            "hostname old\n",
            "hostname old\nntp server <REDACTED>\n",
            NTP,
            {},
            ("add", "system.ntp.servers.<REDACTED>", []),
        ),
        (
            "hostname old\nntp server <REDACTED>\n",
            "hostname old\n",
            NTP,
            {},
            ("remove", "system.ntp.servers.<REDACTED>", []),
        ),
    ],
    ids=[
        "the driver does not say it keeps an omitted secret",
        "only the secret differs",
        "the render still writes a mask",
        "an added component",
        "a removed component",
    ],
)
def test_a_restore_holds_a_change_back_whole_when_it_cannot_be_written_around(
    monkeypatch, running, stored, keeps, codec, held
):
    device, client = restoring(monkeypatch, running, stored, **codec)
    device.keeps_omitted_secret = keeps

    planned = restore_render(client)

    assert (planned["patch"], planned["changes"]) == ("", [])
    assert [(c["op"], c["path"], c["attributes"]) for c in planned["unrendered"]] == [held]
    assert device.applied == []


def test_a_restore_does_not_write_around_a_secret_that_names_the_component(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    device.keeps_omitted_secret = frozenset({"NtpServer"})
    handler = HandlePatchApply()
    handler.node = SimpleNamespace(id=3)
    stored = NtpServer(address="<REDACTED>", prefer=True)
    now = NtpServer(address="<REDACTED>", prefer=False)
    diff = ConfigDiffer().diff(
        desired_config=ComposedConfiguration(system=System(ntp=Ntp(servers={"s": stored}))),
        observed_config=ComposedConfiguration(system=System(ntp=Ntp(servers={"s": now}))),
    )

    writable, held = handler.hold_secrets(device, diff)
    writable, held = handler.write_around_secrets(device, writable, held)

    assert writable.is_empty()
    assert [c.path for c in held.get_all_changes()] == [["system", "ntp", "servers", "s"]]


def test_a_restore_that_wrote_around_a_secret_still_reports_what_it_could_write_and_did_not(monkeypatch):
    device, client = restoring(monkeypatch, "hostname new location <REDACTED>\n", "hostname old location <REDACTED>\n")
    keeping(device)
    planned = restore_render(client)["patch_hash"]
    device.ignores = True  # the node takes nothing

    result = restore_apply(client, planned).result

    assert result["outcome"] == "rollback_incomplete"
    assert [(c["path"], c["attributes"]) for c in result["changes"]] == [("system.config", ["hostname"])]
    assert [(c["path"], c["attributes"]) for c in result["unrendered"]] == [("system.config", ["location"])]


def test_a_restore_writes_around_the_components_it_can_and_holds_back_the_others(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n", leaks=True)  # its hostname line always carries a mask
    device.keeps_omitted_secret = frozenset({"SystemConfig", "NtpServer"})
    handler = HandlePatchApply()
    handler.node = SimpleNamespace(id=3)
    stored = ComposedConfiguration(
        system=System(
            config=SystemConfig(hostname="old", location="<REDACTED>"),
            ntp=Ntp(servers={"a": NtpServer(address="10.0.0.1", prefer=True, source_interface="<REDACTED>")}),
        )
    )
    now = ComposedConfiguration(
        system=System(
            config=SystemConfig(hostname="new", location="<REDACTED>"),
            ntp=Ntp(servers={"a": NtpServer(address="10.0.0.1", prefer=False, source_interface="<REDACTED>")}),
        )
    )
    diff = ConfigDiffer().diff(desired_config=stored, observed_config=now)

    writable, held = handler.write_around_secrets(device, *handler.hold_secrets(device, diff))

    assert [c.path for c in writable.get_all_changes()] == [["system", "ntp", "servers", "a"]]
    assert sorted((c.path[-1], [a.attribute_name for a in c.changed_attributes]) for c in held.get_all_changes()) == [
        ("a", ["source_interface"]),
        ("config", ["hostname"]),
    ]
    assert "<REDACTED>" not in device.render_patch(writable, handler.node).payload


def test_a_restore_whose_patch_would_carry_a_mask_is_not_sent_whatever_let_it_through(monkeypatch):
    device, client = restoring(
        monkeypatch, "hostname new location <REDACTED>\n", "hostname old location <REDACTED>\n", leaks=True
    )
    keeping(device)
    monkeypatch.setattr(HandlePatchRender, "culprits", lambda self, *args: [])  # the checks before it find nothing

    response = HandlePatchRender().handle_hook(client, job("acex.operations.patch.render", **restore_data()))

    assert not response.success
    assert response.error == "the restore would write a masked value"
    assert device.applied == []


def test_a_restore_lists_what_the_plan_of_the_run_said_it_could_not_undo(monkeypatch):
    secret = {"op": "change", "path": "system.snmp", "attributes": ["community"]}
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    planned = restore_render(client, unrestorable=[secret])

    assert planned["unrendered"] == [secret]

    response = restore_apply(client, planned["patch_hash"], unrestorable=[secret])

    assert device.running == "hostname old\n"
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["unrendered"] == [secret]


def test_a_restore_is_not_sent_when_the_node_changed_since_the_plan(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    planned = restore_render(client)["patch_hash"]
    device.running += "ntp server 10.0.0.2\n"

    response = restore_apply(client, planned)

    assert device.applied == []
    assert response.result["outcome"] == "changed"


def test_a_restore_that_fails_partway_is_not_put_back_again_and_says_the_node_may_be_partly_configured(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    planned = restore_render(client)["patch_hash"]
    device.refuses = ["drops"]

    response = restore_apply(client, planned, rollback=True)

    assert not response.success
    assert device.applied == ["no ntp server 10.0.0.1"]  # no rollback of the rollback
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["patch"] == "no ntp server 10.0.0.1\n"
    assert response.result["diff"] == "@@ -1 +1,2 @@\n hostname old\n+ntp server 10.0.0.1"
    assert response.error.endswith("The node may be partly configured.")
    assert response.error_category == "privilege_failed"


def test_a_restore_that_cannot_read_the_node_after_it_failed_says_so(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\nntp server 10.0.0.1\n", "hostname old\n")
    planned = restore_render(client)["patch_hash"]
    device.refuses = ["drops"]
    device.readable = device.reads + 1

    response = restore_apply(client, planned)

    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["diff"] == ""
    assert response.error.endswith("The node may be partly configured. It could not be read after the failure.")


def test_a_restore_to_a_configuration_that_is_gone_fails_before_touching_the_node(monkeypatch):
    device, client = restoring(monkeypatch, "hostname old\n", "hostname old\n")
    client.stored.clear()

    response = HandlePatchRender().handle_hook(client, job("acex.operations.patch.render", **restore_data()))

    assert not response.success
    assert response.error == "The stored configuration 11 to restore the node to is gone"
    assert device.reads == 0


def named(*pairs: tuple[str, str], hostname: str = "old") -> ComposedConfiguration:
    """An intent that names its NTP servers, as a ConfigMap does, apart from the address a device reads them by."""
    servers = {name: NtpServer(address=address) for name, address in pairs}
    return ComposedConfiguration(system=System(config=SystemConfig(hostname=hostname), ntp=Ntp(servers=servers)))


def test_a_rollback_removes_a_component_the_intent_names_apart_from_what_the_node_reads_it_as(monkeypatch):
    device = lines_device(monkeypatch, "hostname old\n")
    client = FakeClient(named(("ntp3", "10.0.0.1")))
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]

    response = apply_failing(client, planned)

    assert device.applied == ["ntp server 10.0.0.1", "no ntp server 10.0.0.1"]
    assert response.result["outcome"] == "rolled_back"


def test_a_restore_touches_only_the_paths_it_is_given_and_says_the_node_differs_from_what_it_left(monkeypatch):
    before, ran = "hostname old\n", "hostname old\nntp server 10.0.0.1\n"
    now = ran + "ntp server 10.0.0.2\n"  # added after the run, by someone else
    device, client = restoring(monkeypatch, now, before)
    planned = restore_render(client, paths=["system.ntp.servers.10.0.0.1"])

    response = restore_apply(client, planned["patch_hash"], paths=["system.ntp.servers.10.0.0.1"])

    assert planned["patch"] == "no ntp server 10.0.0.1\n"
    assert device.running == "hostname old\nntp server 10.0.0.2\n"
    assert response.result["outcome"] == "rollback_incomplete"
    assert response.result["changes"] == []
    assert response.result["diff"] == "@@ -1 +1,2 @@\n hostname old\n+ntp server 10.0.0.2"


def test_a_restore_adds_back_what_the_run_removed(monkeypatch):
    before, ran = "hostname old\nntp server 10.0.0.1\n", "hostname old\n"
    device, client = restoring(monkeypatch, ran, before)
    planned = restore_render(client, paths=["system.ntp.servers.10.0.0.1"])

    response = restore_apply(client, planned["patch_hash"], paths=["system.ntp.servers.10.0.0.1"])

    assert planned["patch"] == "ntp server 10.0.0.1\n"
    assert response.result["outcome"] == "rolled_back"
    assert device.running == before


def test_an_apply_records_what_it_touched_by_the_name_the_plan_gave_and_the_one_the_node_reads(monkeypatch):
    """The intent called the server ntp3; the node reads it by its address."""
    device = lines_device(monkeypatch, "hostname old\n")
    client = FakeClient(named(("ntp3", "10.0.0.1")))

    result = apply(client, render(client)["patch_hash"])

    assert device.running == "hostname old\nntp server 10.0.0.1\n"
    assert result["touched"] == ["system.ntp.servers.ntp3", "system.ntp.servers.10.0.0.1"]


def test_an_apply_records_the_node_s_key_for_what_it_changed_and_removed(monkeypatch):
    lines_device(monkeypatch, "hostname old\nntp server 10.0.0.1\nntp server 10.0.0.2\n")
    client = FakeClient(named(("a", "10.0.0.2"), hostname="new"))
    planned = render(client, prune=True)["patch_hash"]

    result = apply(client, planned, prune=True)

    assert sorted(result["touched"]) == ["system.config", "system.ntp.servers.10.0.0.1"]


def test_a_push_that_failed_records_what_it_touched_even_when_the_node_cannot_be_read_again(device):
    client = FakeClient(desired())
    planned = render(client)["patch_hash"]
    device.refuses = ["applies"]
    device.readable = device.reads + 1  # the read after the push fails

    response = apply_failing(client, planned, rollback=False)

    assert response.result["outcome"] == "failed"
    assert response.result["touched"] == ["system.config"]
    assert response.result["before"] == stored(device)
