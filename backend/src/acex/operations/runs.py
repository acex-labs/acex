"""Runs: an operation ordered on a number of nodes, as one job per node under a batch."""

import csv
import io

from acex.jobs import JobManager
from acex.operations.kinds import OPERATIONS, PATCH_APPLY, PATCH_RENDER, Operation
from acex_devkit.models.job import JobResponse
from acex_devkit.models.operations import NodeResponse, NodeSelection, PatchApplyRequest, Run, RunReport
from acex_devkit.models.pagination import PaginatedResponse
from fastapi import HTTPException, status
from fastapi.concurrency import run_in_threadpool

#: Job type prefixes of the run kinds listed apart. Workflow runs are listed with their workflows.
KINDS = {
    "execute": "acex.operations.execute",
    "actions": "acex.operations.actions.",
    "patch": "acex.operations.patch.",
}


class OperationRuns:
    """Orders runs and reads them back. Only nodes whose NED supports the operation can be in a run."""

    def __init__(self, jobs: JobManager, nodes, neds):
        self.jobs = jobs
        self.nodes = nodes
        self.neds = neds

    async def order(self, operation: Operation, request: NodeSelection, created_by: str) -> Run:
        """Make the run's jobs and publish them. A node that doesn't exist answers 404, and one whose NED
        can't run the operation 422, before any job is made."""
        await self.supporting(operation, request.node_ids)
        return await self.enqueue(operation, operation.items(request), request, created_by)

    async def apply_patch(self, request: PatchApplyRequest, created_by: str) -> Run:
        """Apply a plan on some of its nodes: 404 for a plan that isn't one, 422 naming the nodes it rendered
        no patch for, before any job is made."""
        plan = self.jobs.get(request.plan_id)
        if plan is None or plan.type != PATCH_RENDER.job_type or not plan.children:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No patch plan {request.plan_id}")
        nodes = await self.supporting(PATCH_APPLY, request.node_ids)
        hashes = PATCH_APPLY.planned(self.jobs.children(plan.id))
        unplanned = [node.logical_node.hostname or str(node.id) for node in nodes if node.id not in hashes]
        if unplanned:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Plan {plan.id} has no patch for: {', '.join(unplanned)}",
            )
        return await self.enqueue(PATCH_APPLY, PATCH_APPLY.items_from(request, plan, hashes), request, created_by)

    async def enqueue(self, operation: Operation, items: list, request: NodeSelection, created_by: str) -> Run:
        batch = await run_in_threadpool(
            self.jobs.enqueue_batch, operation.job_type, items, created_by=created_by, request=request
        )
        return self.run(batch)

    async def supporting(self, operation: Operation, node_ids: list[int]) -> list:
        """The nodes, if each one's NED can run the operation: 404 for a node that doesn't exist, 422 naming
        the nodes whose NED can't."""
        nodes = [await self.nodes.get(str(node_id)) for node_id in node_ids]
        capabilities: dict[str, object] = {}
        unsupported = []
        for node in nodes:
            ned_id = node.asset.ned_id
            if ned_id and ned_id not in capabilities:
                driver = self.neds.get_driver_instance(ned_id)
                capabilities[ned_id] = driver.capabilities if driver is not None else None
            if not operation.supported_by(capabilities.get(ned_id)):
                unsupported.append(node.logical_node.hostname or str(node.id))
        if unsupported:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"No {operation.capability[1]} on the driver of: {', '.join(unsupported)}",
            )
        return nodes

    def run(self, batch: JobResponse) -> Run:
        request = {k: v for k, v in (batch.data or {}).items() if k != "node_ids"}
        return Run(
            id=batch.id,
            type=batch.type,
            state=batch.state,
            jobs=batch.children or {},
            request=request or None,
            created_by=batch.created_by,
            created_at=batch.created_at,
            finished_at=batch.finished_at,
        )

    def list(self, kind: str | None, limit: int, offset: int) -> PaginatedResponse[Run]:
        """Runs, newest first; `kind` is "execute", "actions" or "patch"."""
        prefixes = (KINDS[kind],) if kind else tuple(KINDS.values())
        page = self.jobs.list_jobs(type_prefix=prefixes, limit=limit, offset=offset)
        runs = [self.run(self.jobs.get(summary.id)) for summary in page.items if summary.children]
        return PaginatedResponse(items=runs, total=page.total, limit=limit, offset=offset)

    async def report(self, run_id: int) -> RunReport:
        batch = self.jobs.get(run_id)
        if batch is None or batch.type not in OPERATIONS or not batch.children:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No run {run_id}")
        jobs = self.jobs.children(run_id)
        hostnames = {node_id: await self.hostname(node_id) for node_id in {job.subject_id for job in jobs}}
        responses = [
            NodeResponse(
                node_id=job.subject_id,
                hostname=hostnames[job.subject_id],
                job_id=job.id,
                state=job.state,
                result=job.result,
                error=job.error,
                error_category=job.error_category,
                finished_at=job.finished_at,
            )
            for job in jobs
        ]
        responses.sort(key=lambda r: (r.hostname is None, r.hostname or "", r.node_id))
        return RunReport(**self.run(batch).model_dump(), responses=responses)

    async def hostname(self, node_id: int) -> str | None:
        try:
            return (await self.nodes.get(str(node_id))).logical_node.hostname
        except HTTPException:
            return None

    def csv(self, report: RunReport) -> str:
        """The report as CSV: one row per node, or per command for raw commands."""
        operation = OPERATIONS[report.type]
        columns = ["hostname", "node_id", "state", *operation.columns, "error", "finished_at"]
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for response in report.responses:
            node = {
                "hostname": response.hostname,
                "node_id": response.node_id,
                "state": response.state,
                "error": response.error,
                "finished_at": response.finished_at.isoformat() if response.finished_at else None,
            }
            for cells in operation.cells(response.result):
                writer.writerow({**node, **cells})
        return out.getvalue()
