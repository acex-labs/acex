"""The configuration commands that order or print device commands. The client's own patch and run resources and the
installed Cisco driver are used, so that a call they do not have is found here."""

import importlib.metadata
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from acex_cli.commands import node
from acex_cli.diff_formatters import print_diff_tree
from acex_cli.errors import CliError
from acex_client.resources.operations.runs import Patch, Runs
from acex_devkit.configdiffer.configdiffer import ConfigDiffer
from acex_devkit.models.composed_configuration import ComposedConfiguration
from typer.testing import CliRunner

runner = CliRunner()


class _Api:
    """Answers the calls of a patch: a plan and then an apply, each a run of one node."""

    def __init__(self, plan: dict, applied: dict | None = None, job_state: str = "succeeded", error: str | None = None):
        self.results = {1: plan, 2: applied}
        self.job_state = job_state
        self.error = error
        self.posts: list[tuple[str, dict]] = []

    def request(self, method: str, path: str, params=None, json=None, raw=False):
        run = {
            "type": "acex.operations.patch.render",
            "state": self.job_state,
            "jobs": {},
            "created_by": "alice",
            "created_at": "2026-01-01T00:00:00Z",
        }
        if method == "POST":
            self.posts.append((path, json))
            return {**run, "id": 1 if path.endswith("render") else 2}
        run_id = int(path.rsplit("/", 1)[1])
        answer = {
            "node_id": 7,
            "job_id": 70 + run_id,
            "state": self.job_state,
            "result": self.results[run_id],
            "error": self.error,
        }
        return {**run, "id": run_id, "responses": [answer]}


@pytest.fixture
def sdk(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(node, "get_sdk", lambda context: fake)
    return fake


def _serve(sdk, api: _Api) -> _Api:
    sdk.operations = SimpleNamespace(patch=Patch(api), runs=Runs(api))
    return api


def _invoke(*args: str, answer: str = ""):
    return runner.invoke(node.app, list(args), obj=MagicMock(), input=answer)


PLAN = {"patch": "hostname core-1", "patch_hash": "abc", "changes": [{"op": "add", "path": "system.config.hostname"}]}
APPLIED = {"outcome": "applied", "patch": "hostname core-1"}
COMMUNITY = {"op": "remove", "path": "system.snmp.communities.public"}


def test_apply_plans_on_the_api_and_sends_the_plan_when_confirmed(sdk):
    api = _serve(sdk, _Api(PLAN, APPLIED))

    result = _invoke("config", "diff", "apply", "7", answer="y\n")

    assert result.exit_code == 0, result.output
    assert "hostname core-1" in result.output and "Applied." in result.output
    assert api.posts == [
        ("/operations/patch/render", {"paths": [], "prune": False, "node_ids": [7]}),
        ("/operations/patch/apply", {"node_ids": [7], "plan_id": 1, "rollback_on_failure": False}),
    ]


def test_apply_sends_nothing_when_not_confirmed(sdk):
    api = _serve(sdk, _Api(PLAN, APPLIED))

    result = _invoke("config", "diff", "apply", "7", answer="n\n")

    assert result.exit_code == 0
    assert [path for path, _ in api.posts] == ["/operations/patch/render"]


def test_apply_takes_parts_of_the_config_and_removals(sdk):
    api = _serve(sdk, _Api(PLAN, APPLIED))

    _invoke("config", "diff", "apply", "7", "--path", "system.ntp", "-p", "system.snmp", "--prune", answer="n\n")

    assert api.posts[0][1] == {"paths": ["system.ntp", "system.snmp"], "prune": True, "node_ids": [7]}


def test_apply_says_that_what_only_the_node_holds_stays_without_prune(sdk):
    api = _serve(sdk, _Api({"patch": ""}))

    result = _invoke("config", "diff", "apply", "7")

    assert result.exit_code == 0
    assert "Nothing to send" in result.output and "--prune removes it" in result.output
    assert "Are you sure" not in result.output and len(api.posts) == 1


def test_apply_fails_when_the_driver_can_write_none_of_the_changes(sdk):
    _serve(sdk, _Api({"patch": "", "unrendered": [COMMUNITY]}))

    result = _invoke("config", "diff", "apply", "7")

    assert result.exit_code == 1
    assert "remove system.snmp.communities.public" in result.output


@pytest.mark.parametrize(
    ("applied", "said"),
    [
        ({"outcome": "residual", "changes": [COMMUNITY]}, "still differs"),
        ({"outcome": "changed"}, "Nothing was sent"),
    ],
)
def test_apply_fails_when_the_node_does_not_end_up_as_planned(sdk, applied, said):
    _serve(sdk, _Api(PLAN, applied))

    result = _invoke("config", "diff", "apply", "7", answer="y\n")

    assert result.exit_code == 1
    assert said in result.output


def test_apply_says_why_the_node_could_not_be_read(sdk):
    api = _serve(sdk, _Api(PLAN, job_state="failed", error="no management connection"))

    result = _invoke("config", "diff", "apply", "7")

    assert result.exit_code == 1
    assert "no management connection" in result.output and len(api.posts) == 1


def test_apply_stops_waiting_when_no_worker_takes_the_run(sdk, monkeypatch):
    monkeypatch.setattr(node, "RUN_TIMEOUT", 0)
    _serve(sdk, _Api(PLAN, job_state="queued"))

    result = _invoke("config", "diff", "apply", "7")

    assert result.exit_code == 1
    assert "Check that a worker is running" in result.output


def _cisco(sdk):
    driver = importlib.metadata.entry_points(group="acex.neds")["cisco-iosxe-cli"].load()()
    asset = SimpleNamespace(type="asset", ned_id="cisco-iosxe-cli", os_version=None, hardware_model="lab")
    sdk.neds.get_driver_instance.return_value = driver
    sdk.inventory.node_instances.get.return_value = SimpleNamespace(id=7, logical_node_id=7, asset=asset)


def _config(hostname: str) -> ComposedConfiguration:
    value = {"value": hostname, "metadata": {}}
    return ComposedConfiguration.model_validate(
        {"system": {"config": {"hostname": {"name": "hostname", "type": "hostname", "hostname": value}}}}
    )


def test_show_local_render_prints_the_commands(sdk, monkeypatch):
    _cisco(sdk)
    monkeypatch.setattr(node, "_compile_local", lambda sdk, identifier, directory: ComposedConfiguration())

    result = _invoke("config", "show", "local", "7", "--dir", ".", "--render")

    assert result.exit_code == 0, result.output
    assert "spanning-tree mode" in result.output


def test_diff_plan_prints_the_commands(sdk, monkeypatch):
    _cisco(sdk)
    diff = ConfigDiffer().diff(desired_config=ComposedConfiguration(), observed_config=ComposedConfiguration())
    monkeypatch.setattr(node, "_diff", lambda sdk, node_instance: diff)

    result = _invoke("config", "diff", "plan", "7", "--format", "commands")

    assert result.exit_code == 0, result.output
    assert "RenderResult" not in result.output and "payload=" not in result.output


def test_a_driver_that_is_not_installed_is_named(sdk, monkeypatch):
    _cisco(sdk)
    sdk.neds.get_driver_instance.return_value = None
    monkeypatch.setattr(node, "_compile_local", lambda sdk, identifier, directory: ComposedConfiguration())

    result = _invoke("config", "show", "local", "7", "--dir", ".", "--render")

    assert isinstance(result.exception, CliError)
    assert "cisco-iosxe-cli is not installed" in str(result.exception)


def test_the_diff_tree_names_the_type_of_a_component(capsys):
    observed = ComposedConfiguration.model_validate({"system": {"config": {"hostname": {"value": "old"}}}})
    desired = ComposedConfiguration.model_validate({"system": {"config": {"hostname": {"value": "new"}}}})

    print_diff_tree(ConfigDiffer().diff(desired_config=desired, observed_config=observed))

    printed = capsys.readouterr().out
    assert "SystemConfig: config" in printed
    assert "<class" not in printed
