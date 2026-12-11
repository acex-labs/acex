"""Operations on a node: acex.operations.execute runs raw commands, acex.operations.actions.<action>
runs one of devkit's ACTIONS. Both log in with the node's own credentials over its management connection."""

import asyncio
import logging
from typing import Any

from acex_client import Acex
from acex_devkit.drivers import NetworkElementDriver, Session
from acex_devkit.models.actions import ACTIONS, ActionParams
from acex_devkit.models.job import JobResponse
from acex_devkit.models.operations import ActionData, CommandOutput, ExecuteData, ExecuteResult
from pydantic import BaseModel

from acex_worker.neds import load_ned

from .base_handler import Handler

log = logging.getLogger("acex_worker")


class NodeOperation(Handler):
    """Opens a session to the job's node and runs `operate` in it. Nothing is retried: a failure is the
    job's error."""

    data: type[BaseModel]
    #: The job being run: what the operation uploads is told to come from it.
    job_id: int | None = None

    def handle(self, client: Acex, job: JobResponse) -> BaseModel:
        self.job_id = job.id
        data = self.data.model_validate(job.data)
        log.info(f"Job {job.id}: {job.type} on node {data.node_id}")
        return self.on_node(client, data.node_id, data)

    def on_node(self, client: Acex, node_id: int, data: Any) -> BaseModel:
        """Run `operate` with `data` in a session to the node."""
        return self.in_session(client, client.inventory.node_instances.get(node_id), data)

    def in_session(self, client: Acex, node: Any, data: Any) -> BaseModel:
        driver = load_ned(client, node.asset.ned_id)
        # Client actions take keyword arguments only.
        credentials = [client.inventory.credentials.secret(id=credential.id) for credential in node.credentials]
        return asyncio.run(self.run(driver, driver.session(node, credentials), data))

    async def run(self, driver: NetworkElementDriver, session: Session, data: Any) -> BaseModel:
        async with session:
            return await self.operate(driver, session, data)

    async def operate(self, driver: NetworkElementDriver, session: Session, data: Any) -> BaseModel:
        raise NotImplementedError


class HandleExecute(NodeOperation):
    """Runs the commands in order. Output is masked by the node's NED before it is reported, so nothing
    secret a device prints ends up in the job."""

    data = ExecuteData

    async def operate(self, driver: NetworkElementDriver, session: Session, data: ExecuteData) -> ExecuteResult:
        outputs = await session.execute(data.commands)
        return ExecuteResult(
            outputs=[
                CommandOutput(command=command, output=driver.mask(output))
                for command, output in zip(data.commands, outputs, strict=True)
            ]
        )


class HandleAction(NodeOperation):
    """Any action in devkit's ACTIONS, named by the job type, and reported as the driver's result is."""

    PREFIX = "acex.operations.actions."

    def handle(self, client: Acex, job: JobResponse) -> BaseModel:
        spec = ACTIONS[job.type.removeprefix(self.PREFIX)]
        data = ActionData[spec.params].model_validate(job.data)
        log.info(f"Job {job.id}: {spec.name} on node {data.node_id}")
        return self.on_node(client, data.node_id, data.params)

    async def operate(self, driver: NetworkElementDriver, session: Session, params: ActionParams) -> BaseModel:
        return await session.run_action(params)
