from typing import Literal

from acex_devkit.models.actions import ACTIONS
from acex_devkit.models.operations import (
    ActionRequest,
    ExecuteRequest,
    PatchApplyRequest,
    PatchRenderRequest,
    PatchRollbackRequest,
    Run,
    RunReport,
)

from acex_client.resources.base import ActionMixin, ListMixin, Resource, action


class Execute(Resource, ActionMixin):
    """Raw commands — `/operations/execute`.

    `client.operations.execute([1, 2], ["show version"])` orders a run and returns it; read each node's
    masked output with `client.operations.runs.get(run.id)` once workers have run it.
    """

    path = "/operations"
    response_model = Run  # type: ignore
    list_model = Run  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("POST", "execute")
    def run(self, payload: ExecuteRequest) -> Run: ...

    def __call__(self, node_ids: list[int], commands: list[str]) -> Run:
        return self.run(payload=ExecuteRequest(node_ids=node_ids, commands=commands))


class Actions(Resource, ActionMixin):
    """Abstract actions — `/operations/actions/<action>`: the same params and result for every vendor.

    `client.operations.actions.run("ping", [1, 2], target="10.0.0.1", count=5)` orders a run of any action
    in devkit's ACTIONS and returns it; `ping(...)` is the same for ping.
    """

    path = "/operations/actions"
    response_model = Run  # type: ignore
    list_model = Run  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    def run(self, action: str, node_ids: list[int], **params) -> Run:
        """Order `action` on each node. Params are checked against the action's model before sending."""
        spec = ACTIONS.get(action)
        if spec is None:
            raise ValueError(f"No action '{action}'; there are: {', '.join(ACTIONS)}")
        request = ActionRequest[spec.params](node_ids=node_ids, params=spec.params(**params))
        return Run.model_validate(
            self.rest.request("POST", f"{self.path}/{action}", json=request.model_dump(mode="json"))
        )

    def ping(self, node_ids: list[int], **params) -> Run:
        return self.run("ping", node_ids, **params)


class Patch(Resource, ActionMixin):
    """Config patches — `/operations/patch/*`: bring a path of each node's configuration to its desired state.

    `client.operations.patch.render([1, 2], paths=["system.ntp"])` orders a plan, rendering each node's patch from
    a live read; `client.operations.patch.apply(plan.id, [1])` sends it to the nodes chosen from the plan.
    `client.operations.patch.rollback(run.id, [1])` plans putting back what an apply run changed, which is applied
    the same way.
    """

    path = "/operations/patch"
    response_model = Run  # type: ignore
    list_model = Run  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("POST", "render")
    def run_render(self, payload: PatchRenderRequest) -> Run: ...

    @action("POST", "apply")
    def run_apply(self, payload: PatchApplyRequest) -> Run: ...

    @action("POST", "rollback")
    def run_rollback(self, payload: PatchRollbackRequest) -> Run: ...

    def render(self, node_ids: list[int], paths: list[str] = (), prune: bool = False) -> Run:
        return self.run_render(payload=PatchRenderRequest(node_ids=node_ids, paths=list(paths), prune=prune))

    def apply(self, plan_id: int, node_ids: list[int], rollback_on_failure: bool = False) -> Run:
        request = PatchApplyRequest(plan_id=plan_id, node_ids=node_ids, rollback_on_failure=rollback_on_failure)
        return self.run_apply(payload=request)

    def rollback(self, run_id: int, node_ids: list[int]) -> Run:
        return self.run_rollback(payload=PatchRollbackRequest(run_id=run_id, node_ids=node_ids))


class Runs(Resource, ListMixin, ActionMixin):
    """Runs — `/operations/runs`. `query(kind="execute"|"actions"|"patch")` lists runs newest first; `get()` one
    run with each node's response, sorted by hostname."""

    path = "/operations/runs"
    response_model = RunReport  # type: ignore
    list_model = Run  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("GET", "{run_id}")
    def get(self, run_id: int) -> RunReport: ...

    def report(self, run_id: int, format: Literal["csv", "json"] = "csv") -> bytes:
        """The run's report as a file's contents."""
        return self.rest.download(f"{self.path}/{run_id}/report", params={"format": format})
