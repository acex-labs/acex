"""acex.operations.patch.render renders the patch a node's configuration needs within its scope;
acex.operations.patch.apply sends it. Both read the node live and diff that against its desired configuration,
and upload each read as the node's observed configuration."""

import asyncio
import difflib
import hashlib
import logging
from typing import Any

from acex_client import Acex
from acex_client.exceptions import AcexHTTPError
from acex_devkit.configdiffer import ConfigDiffer, Diff
from acex_devkit.configdiffer.diff import ComponentChange, ComponentDiffOp
from acex_devkit.drivers import NetworkElementDriver, Session
from acex_devkit.models.composed_configuration import ComposedConfiguration
from acex_devkit.models.config_snapshot import ConfigReadReason, DeviceConfigUpload
from acex_devkit.models.operations import (
    PatchApplyData,
    PatchApplyResult,
    PatchChange,
    PatchOutcome,
    PatchRenderData,
    PatchRenderResult,
    PatchScope,
)
from acex_devkit.normalizer import MASK
from pydantic import BaseModel

from .base_handler import FailedWithResult
from .execute import NodeOperation

log = logging.getLogger("acex_worker")

DIFF_LINES = 40


def text_diff(before: str, after: str) -> str:
    """How `after` reads against `before`, as diff lines without the file header, cut off after DIFF_LINES."""
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=1))[2:]
    cut = len(lines) - DIFF_LINES
    return "\n".join(lines[:DIFF_LINES] + ([f"... {cut} more lines"] if cut > 0 else []))


class PatchOperation(NodeOperation):
    """Holds the node and its desired configuration while a session to it is open."""

    seen = ""  # the last read, as it was parsed: normalized and masked

    def on_node(self, client: Acex, node_id: int, data: Any) -> BaseModel:
        self.client = client
        self.node = client.inventory.node_instances.get(node_id)
        self.desired = client.inventory.logical_nodes.configuration(id=self.node.logical_node_id).configuration
        return self.in_session(client, self.node, data)

    async def observe(
        self,
        driver: NetworkElementDriver,
        session: Session,
        reason: ConfigReadReason = ConfigReadReason.before_apply,
    ) -> ComposedConfiguration:
        """The node's configuration, read live. The read is masked before it is parsed, as an uploaded one is,
        so a secret the device shows hashed matches the desired one. The read is uploaded saying why it was
        made: a change found before the patch was made outside the intent flow, one after it is the patch."""
        raw = await session.get_config()
        await asyncio.to_thread(self.upload, raw, reason)
        self.seen = driver.mask(driver.normalize(raw))
        return driver.parse(self.seen, self.node).configuration

    async def read(
        self,
        driver: NetworkElementDriver,
        session: Session,
        scope: PatchScope,
        reason: ConfigReadReason = ConfigReadReason.before_apply,
    ) -> Diff:
        """What differs within the scope, read live."""
        observed = await self.observe(driver, session, reason)
        diff = ConfigDiffer().diff(desired_config=self.desired, observed_config=observed)
        return diff.scoped(scope.paths, scope.prune)

    def render(self, driver: NetworkElementDriver, diff: Diff) -> tuple[str, Diff, Diff]:
        """The patch, the part of the diff it writes, and the part the NED can't write."""
        if diff.is_empty():
            return "", diff, diff
        result = driver.render_patch(diff, self.node)
        unrendered = result.metadata.unrendered
        rendered, left_out = self.split(diff, lambda change: change.path not in unrendered)
        if not rendered.is_empty() and not result.payload.strip():
            paths = ", ".join(".".join(change.path) for change in rendered.get_all_changes())
            raise RuntimeError(f"{type(driver).__name__} renders nothing for {paths}")
        return result.payload, rendered, left_out

    @staticmethod
    def split(diff: Diff, keep) -> tuple[Diff, Diff]:
        """The diff's changes `keep` holds for, and the others."""
        parts = [
            {op: [c for c in getattr(diff, op) if keep(c) == wanted] for op in ("added", "changed", "removed")}
            for wanted in (True, False)
        ]
        return diff.model_copy(update=parts[0]), diff.model_copy(update=parts[1])

    def irreversible(self, driver: NetworkElementDriver, rendered: Diff) -> list[ComponentChange]:
        """The push's changes a rollback could not undo: a secret reads masked, so it cannot be written back."""
        changes = rendered.get_all_changes()
        replaced = [change for change in changes if MASK in repr(change.before)]
        others = [change for change in changes if change not in replaced]
        written = self.culprits(driver, rendered, others, lambda patch: driver.mask(patch).strip() != patch.strip())
        risky = [change for change in changes if change in replaced or change in written]
        if not risky or rendered.observed is None:
            return risky
        # What a masked read of the node shows once the push is in.
        after = driver.parse(driver.mask(driver.render(self.desired, self.node).payload), self.node).configuration
        found = ConfigDiffer().flatten(after)
        undo = ConfigDiffer().diff(desired_config=rendered.observed, observed_config=after)
        held = self.without_secrets(driver, undo.scoped([".".join(c.path) for c in risky], prune=True))[1]
        return [
            change
            for change in risky
            if (change.op != ComponentDiffOp.REMOVE and tuple(change.path) not in found)
            or any(h.path[: len(change.path)] == change.path for h in held)
        ]

    def culprits(self, driver: NetworkElementDriver, diff: Diff, changes: list[ComponentChange], bad) -> list:
        """The changes whose patch `bad` holds for. One render clears a set with none; a set with one is halved."""
        if not changes:
            return []
        ids = {id(change) for change in changes}
        patch = driver.render_patch(self.split(diff, lambda other: id(other) in ids)[0], self.node).payload
        if not bad(patch):
            return []
        if len(changes) == 1:
            return changes
        half = len(changes) // 2
        return self.culprits(driver, diff, changes[:half], bad) + self.culprits(driver, diff, changes[half:], bad)

    def without_secrets(self, driver: NetworkElementDriver, diff: Diff) -> tuple[Diff, list[ComponentChange]]:
        """The diff without the changes whose rendering holds a masked secret, which would write the mask itself,
        and those changes."""
        secret = self.culprits(driver, diff, diff.get_all_changes(), lambda patch: MASK in patch)
        writable, held = self.split(diff, lambda change: change not in secret)
        return writable, held.get_all_changes()

    def upload(self, raw: str, reason: ConfigReadReason) -> None:
        """Keep the read as the node's observed configuration. Never fails the job."""
        upload = DeviceConfigUpload(content=raw, reason=reason, job_id=self.job_id)
        try:
            self.client.inventory.node_instances.upload_observed(self.node.id, payload=upload)
        except AcexHTTPError as exc:
            if exc.status_code != 409:  # 409: unchanged since the last one
                log.warning(f"Node {self.node.id}: uploading the configuration read failed: {exc}")

    @staticmethod
    def digest(patch: str) -> str:
        return hashlib.sha256(patch.encode()).hexdigest()

    @staticmethod
    def changes(diff: Diff) -> list[PatchChange]:
        return PatchOperation.describe(diff.get_all_changes())

    @staticmethod
    def describe(changes: list[ComponentChange]) -> list[PatchChange]:
        return [
            PatchChange(
                op=change.op,
                path=".".join(change.path),
                attributes=[attribute.attribute_name for attribute in change.changed_attributes],
            )
            for change in changes
        ]


class HandlePatchRender(PatchOperation):
    """Renders the patch and reports it masked, with a hash of it unmasked for an apply to check against."""

    data = PatchRenderData

    async def operate(self, driver: NetworkElementDriver, session: Session, data: PatchRenderData) -> BaseModel:
        patch, rendered, unrendered = self.render(driver, await self.read(driver, session, data))
        try:
            irreversible = self.irreversible(driver, rendered)
        except Exception as exc:  # an apply that asks for a rollback checks again, and refuses if it cannot
            log.warning(
                f"Node {data.node_id}: could not check whether the patch can be rolled back ({type(exc).__name__})"
            )
            irreversible = []
        return PatchRenderResult(
            patch=driver.mask(patch),
            patch_hash=self.digest(patch) if patch else None,
            changes=self.changes(rendered),
            unrendered=self.changes(unrendered),
            irreversible=self.describe(irreversible),
        )


class HandlePatchApply(PatchOperation):
    """Renders the patch again and sends it only if it is the one planned, then reads the node once more to
    see that nothing it could write differs within the scope any more. If the push fails and the job asks
    for it, the node is put back as it was before."""

    data = PatchApplyData

    async def operate(self, driver: NetworkElementDriver, session: Session, data: PatchApplyData) -> BaseModel:
        patch, rendered, unrendered = self.render(driver, await self.read(driver, session, data))
        if self.digest(patch) != data.patch_hash:
            log.info(f"Node {data.node_id}: not patched, it renders another patch than plan {data.plan_id}")
            return PatchApplyResult(
                outcome=PatchOutcome.changed, changes=self.changes(rendered), unrendered=self.changes(unrendered)
            )
        if data.rollback_on_failure and (irreversible := self.unrollbackable(driver, rendered)):
            log.info(f"Node {data.node_id}: not patched, a rollback could not undo it")
            return PatchApplyResult(
                outcome=PatchOutcome.irreversible,
                changes=self.describe(irreversible),
                unrendered=self.changes(unrendered),
            )
        before_text = self.seen
        try:
            output = await session.apply(patch)
        except Exception as error:
            if not data.rollback_on_failure or rendered.observed is None:
                raise
            raise await self.roll_back(driver, session, rendered, before_text, patch, error) from error
        left_out = [change.path for change in unrendered.get_all_changes()]
        after = await self.read(driver, session, data, ConfigReadReason.after_apply)
        residual, _ = self.split(after, lambda change: change.path not in left_out)
        return PatchApplyResult(
            outcome=PatchOutcome.residual if not residual.is_empty() else PatchOutcome.applied,
            patch=driver.mask(patch),
            output=driver.mask(str(output or "")),
            changes=self.changes(residual),
            unrendered=self.changes(unrendered),
        )

    def unrollbackable(self, driver: NetworkElementDriver, rendered: Diff) -> list[ComponentChange]:
        """What a rollback could not undo, or a failure to tell, which stops the push as well."""
        try:
            return self.irreversible(driver, rendered)
        except Exception as exc:
            reason = driver.mask(str(exc)).strip()
            raise RuntimeError(
                f"The push was not sent: could not check that a rollback can undo it ({reason})"
            ) from exc

    async def roll_back(
        self,
        driver: NetworkElementDriver,
        session: Session,
        pushed: Diff,
        before_text: str,
        sent: str,
        error: Exception,
    ) -> FailedWithResult:
        """One attempt to put what the push touched back as `pushed.observed` had it, returned as the job's failure
        with the outcome. `rolled_back` only when the node reads exactly as before: the differ cannot see all."""
        log.warning(f"Node {self.node.id}: the push failed, rolling it back")
        paths = [".".join(change.path) for change in pushed.get_all_changes()]
        patch = output = ""
        held: list[ComponentChange] = []
        left_out: list[ComponentChange] = []
        residual: list[ComponentChange] = []
        problem = None
        try:
            diff = await self.back_to(driver, session, pushed.observed, paths)
            writable, held = self.without_secrets(driver, diff)
            patch, _, unrendered = self.render(driver, writable)
            left_out = unrendered.get_all_changes()
            if MASK in patch:  # safety net for the check above: never write a masked value
                raise RuntimeError("the rollback would write a masked value")
            if patch:
                output = await session.apply(patch)
                diff = await self.back_to(driver, session, pushed.observed, paths)
            skipped = [change.path for change in [*held, *left_out]]
            residual = [change for change in diff.get_all_changes() if change.path not in skipped]
        except Exception as exc:
            log.error(f"Node {self.node.id}: the rollback failed ({type(exc).__name__})")
            problem = f"The rollback failed: {driver.mask(str(exc)).strip()}"
        wrote_secret = driver.mask(sent).strip() != sent.strip()  # a mask ends the text with a newline
        complete = not (problem or held or wrote_secret) and self.seen == before_text
        result = PatchApplyResult(
            outcome=PatchOutcome.rolled_back if complete else PatchOutcome.rollback_incomplete,
            patch=driver.mask(patch),
            output=driver.mask(str(output or "")),
            changes=self.describe(residual),
            unrendered=self.describe([*held, *left_out]),
            diff="" if complete else text_diff(before_text, self.seen),
        )
        notes = ["The push was rolled back." if complete else problem or "The node does not read as before the push."]
        if problem:
            notes.append("The node may be partly configured.")
        if held or wrote_secret:
            notes.append("A secret cannot be restored or checked.")
        return FailedWithResult(error, result, " ".join(notes))

    async def back_to(
        self, driver: NetworkElementDriver, session: Session, before: ComposedConfiguration, paths: list[str]
    ) -> Diff:
        """What differs at `paths` from `before`, read live: what a rollback writes, the push's additions removed."""
        observed = await self.observe(driver, session, ConfigReadReason.after_apply)
        return ConfigDiffer().diff(desired_config=before, observed_config=observed).scoped(paths, prune=True)
