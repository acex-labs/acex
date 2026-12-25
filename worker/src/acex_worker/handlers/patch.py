"""acex.operations.patch.render renders the patch a node's configuration needs within its scope;
acex.operations.patch.apply sends it. Both read the node live and diff that against its desired configuration,
and upload each read as the node's observed configuration. A job that names a stored configuration to restore
to has that, parsed, as its desired configuration: the patch is then a rollback of an earlier apply."""

import asyncio
import difflib
import hashlib
import logging
from typing import Any

from acex_client import Acex
from acex_client.exceptions import AcexHTTPError
from acex_devkit.configdiffer import ConfigDiffer, Diff
from acex_devkit.configdiffer.diff import AttributeChange, ComponentChange, ComponentDiffOp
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
    PatchRestore,
    PatchScope,
)
from acex_devkit.normalizer import MASK
from pydantic import BaseModel

from .base_handler import FailedWithResult
from .execute import NodeOperation

log = logging.getLogger("acex_worker")

DIFF_LINES = 40
OPS = ("added", "changed", "removed")


def text_diff(before: str, after: str) -> str:
    """How `after` reads against `before`, as diff lines without the file header, cut off after DIFF_LINES."""
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=1))[2:]
    cut = len(lines) - DIFF_LINES
    return "\n".join(lines[:DIFF_LINES] + ([f"... {cut} more lines"] if cut > 0 else []))


class PatchOperation(NodeOperation):
    """Holds the node and its desired configuration while a session to it is open."""

    seen = ""  # the last read, as it was parsed: normalized and masked
    restoring = False  # the job puts the node back to a stored configuration
    restore = ""  # that configuration's text
    tree: ComposedConfiguration | None = None  # the last read, parsed

    def on_node(self, client: Acex, node_id: int, data: Any) -> BaseModel:
        self.client = client
        self.node = client.inventory.node_instances.get(node_id)
        self.restoring = data.restore_to is not None
        if self.restoring:
            stored = client.inventory.node_instances.get_observed(node_id, data.restore_to)
            if stored is None or not isinstance(stored.content, str):
                raise RuntimeError(f"The stored configuration {data.restore_to} to restore the node to is gone")
            self.restore = stored.content
        else:
            self.desired = client.inventory.logical_nodes.configuration(id=self.node.logical_node_id).configuration
        return self.in_session(client, self.node, data)

    def target(self, driver: NetworkElementDriver) -> None:
        """A restore's desired configuration is the stored one, parsed as a read of the node is."""
        if self.restoring:
            self.desired = driver.parse(self.restore, self.node).configuration

    def touched(self, pushed: Diff, after: ComposedConfiguration | None) -> list[str]:
        """The paths of what a push touched, by the keys the node's own configuration gives as well as the plan's:
        the intent names a component in a collection apart from what the node reads it as (an NTP server
        `ntp3` is `10.0.0.1`), and a path of the plan's alone would miss it. `after` is the node as read once the
        push was done, if it could be; without it a component the push added is only known by the plan's name."""
        differ = ConfigDiffer()
        found = {
            "before": differ.flatten(pushed.observed) if pushed.observed is not None else {},
            "after": differ.flatten(after) if after is not None else {},
        }
        paths: dict[str, None] = {}
        for change in pushed.get_all_changes():
            path = tuple(change.path)
            keys = [path]
            side, model = ("after", change.after) if change.op == ComponentDiffOp.ADD else ("before", change.before)
            if change.op != ComponentDiffOp.REMOVE and (identity := differ.identity(model)):
                keys += [p for p, m in found[side].items() if p[:-1] == path[:-1] and differ.identity(m) == identity]
            paths.update(dict.fromkeys(".".join(key) for key in keys))
        return list(paths)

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
        self.tree = driver.parse(self.seen, self.node).configuration
        return self.tree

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
        """The patch, the part of the diff it writes, and the part it can't: what the NED can't write and, for a
        restore, what would write a masked secret."""
        held = diff.model_copy(update={op: [] for op in OPS})
        if self.restoring and not diff.is_empty():
            diff, held = self.write_around_secrets(driver, *self.hold_secrets(driver, diff))
        if diff.is_empty():
            return "", diff, held
        result = driver.render_patch(diff, self.node)
        unrendered = result.metadata.unrendered
        rendered, left_out = self.split(diff, lambda change: change.path not in unrendered)
        if not rendered.is_empty() and not result.payload.strip():
            paths = ", ".join(".".join(change.path) for change in rendered.get_all_changes())
            raise RuntimeError(f"{type(driver).__name__} renders nothing for {paths}")
        if self.restoring and MASK in result.payload:  # safety net for the checks above: never write a masked value
            raise RuntimeError("the restore would write a masked value")
        return (
            result.payload,
            rendered,
            left_out.model_copy(update={op: [*getattr(left_out, op), *getattr(held, op)] for op in OPS}),
        )

    @staticmethod
    def split(diff: Diff, keep) -> tuple[Diff, Diff]:
        """The diff's changes `keep` holds for, and the others."""
        parts = [{op: [c for c in getattr(diff, op) if keep(c) == wanted] for op in OPS} for wanted in (True, False)]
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

    def hold_secrets(self, driver: NetworkElementDriver, diff: Diff) -> tuple[Diff, Diff]:
        """The diff without the changes whose rendering holds a masked secret, which would write the mask itself,
        and those changes."""
        secret = self.culprits(driver, diff, diff.get_all_changes(), lambda patch: MASK in patch)
        return self.split(diff, lambda change: change not in secret)

    def write_around_secrets(self, driver: NetworkElementDriver, diff: Diff, held: Diff) -> tuple[Diff, Diff]:
        """A changed component whose driver keeps an omitted secret is written without it, so the rest of the change is
        put back. The secret stays listed as held back: it is neither put back nor checked."""
        tree = held.desired.model_copy(deep=True) if held.desired is not None else None
        components = ConfigDiffer().flatten(tree)
        found: list[tuple[ComponentChange, ComponentChange, ComponentChange]] = []
        for change in held.changed:
            secrets = self.masked(change)
            others = [a for a in change.changed_attributes if a.attribute_name not in secrets]
            component = components.get(tuple(change.path))
            identity = getattr(change.after, "identity_fields", ())
            if (
                change.component_type_name not in driver.keeps_omitted_secret
                or not (secrets and others and component is not None)
                or set(secrets) & set(identity)
            ):
                continue
            without = change.after.model_copy()  # a codec reads the component from the change or from the tree
            for name in secrets:
                setattr(component, name, None)
                setattr(without, name, None)
            behind = [AttributeChange(attribute_name=name, after=getattr(change.after, name)) for name in secrets]
            found.append(
                (
                    change,
                    change.model_copy(
                        update={"changed_attributes": others, "after": without, "after_dict": without.model_dump()}
                    ),
                    change.model_copy(update={"changed_attributes": behind}),
                )
            )
        trial = held.model_copy(update={"desired": tree, "added": [], "removed": [], "changed": [f[1] for f in found]})
        bad = {id(change) for change in self.culprits(driver, trial, trial.changed, lambda patch: MASK in patch)}
        written = [f for f in found if id(f[1]) not in bad]
        if not written:
            return diff, held
        gone = {id(f[0]) for f in written}
        return (
            diff.model_copy(update={"desired": tree, "changed": [*diff.changed, *(f[1] for f in written)]}),
            held.model_copy(
                update={"changed": [*(c for c in held.changed if id(c) not in gone), *(f[2] for f in written)]}
            ),
        )

    @staticmethod
    def masked(change: ComponentChange) -> list[str]:
        """The attributes of the component, as the change leaves it, that hold a masked secret."""
        return [name for name, value in change.after if value is not None and MASK in repr(value)]

    def without_secrets(self, driver: NetworkElementDriver, diff: Diff) -> tuple[Diff, list[ComponentChange]]:
        writable, held = self.hold_secrets(driver, diff)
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
    def stored_hash(text: str) -> str:
        """The hash the backend keeps a stored configuration under."""
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    def left_out(self, unrendered: Diff, data: PatchRestore) -> list[PatchChange]:
        """What the patch can't write, and what a restore can't put back whatever it writes, once for each component."""
        listed = self.changes(unrendered)
        paths = {change.path for change in listed}
        return [*listed, *(change for change in data.unrestorable if change.path not in paths)]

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
        self.target(driver)
        patch, rendered, unrendered = self.render(driver, await self.read(driver, session, data))
        return PatchRenderResult(
            patch=driver.mask(patch),
            patch_hash=self.digest(patch) if patch else None,
            changes=self.changes(rendered),
            unrendered=self.left_out(unrendered, data),
            irreversible=self.describe(self.undoable(driver, rendered)),
        )

    def undoable(self, driver: NetworkElementDriver, rendered: Diff) -> list[ComponentChange]:
        """What a rollback of the push could not undo: nothing for a restore, and all of it when that cannot be told,
        as a rollback of the run would otherwise take a secret it could not see for put back."""
        if self.restoring:
            return []
        try:
            return self.irreversible(driver, rendered)
        except Exception as exc:
            log.warning(
                f"Node {self.node.id}: could not check whether the patch can be rolled back ({type(exc).__name__})"
            )
            return rendered.get_all_changes()


class HandlePatchApply(PatchOperation):
    """Renders the patch again and sends it only if it is the one planned, then reads the node once more to
    see that nothing it could write differs within the scope any more. If the push fails and the job asks
    for it, the node is put back as it was before. The job of a rollback plan is the same, and reports
    whether the node reads as the stored configuration again."""

    data = PatchApplyData

    async def operate(self, driver: NetworkElementDriver, session: Session, data: PatchApplyData) -> BaseModel:
        self.target(driver)
        patch, rendered, unrendered = self.render(driver, await self.read(driver, session, data))
        skipped = self.left_out(unrendered, data)
        if self.digest(patch) != data.patch_hash:
            log.info(f"Node {data.node_id}: not patched, it renders another patch than plan {data.plan_id}")
            return PatchApplyResult(outcome=PatchOutcome.changed, changes=self.changes(rendered), unrendered=skipped)
        automatic = data.rollback_on_failure and not self.restoring
        if automatic and (irreversible := self.unrollbackable(driver, rendered)):
            log.info(f"Node {data.node_id}: not patched, a rollback could not undo it")
            return PatchApplyResult(
                outcome=PatchOutcome.irreversible, changes=self.describe(irreversible), unrendered=skipped
            )
        before_text = self.seen
        before = self.stored_hash(before_text)
        try:
            output = await session.apply(patch)
        except Exception as error:
            if self.restoring:
                raise await self.restore_failed(driver, session, rendered, patch, skipped, before, error) from error
            if not automatic or rendered.observed is None:
                failed = PatchApplyResult(
                    outcome=PatchOutcome.failed,
                    patch=driver.mask(patch),
                    unrendered=skipped,
                    before=before,
                    touched=self.touched(rendered, await self.left_by(driver, session)),
                )
                raise FailedWithResult(error, failed) from error
            raise await self.roll_back(driver, session, rendered, before_text, patch, error) from error
        left_out = {
            tuple(c.path): {a.attribute_name for a in c.changed_attributes} for c in unrendered.get_all_changes()
        }
        after = await self.read(driver, session, data, ConfigReadReason.after_apply)
        residual, _ = self.split(after, lambda change: not self.is_left_out(change, left_out))
        result = PatchApplyResult(
            outcome=PatchOutcome.residual if not residual.is_empty() else PatchOutcome.applied,
            patch=driver.mask(patch),
            output=driver.mask(str(output or "")),
            changes=self.changes(residual),
            unrendered=skipped,
            before=before,
            touched=self.touched(rendered, self.tree),
        )
        return self.restored(result) if self.restoring else result

    @staticmethod
    def is_left_out(change: ComponentChange, left_out: dict[tuple[str, ...], set[str]]) -> bool:
        """Whether the patch could not write what the change differs in: the component, or all its attributes."""
        held = left_out.get(tuple(change.path))
        return held is not None and {a.attribute_name for a in change.changed_attributes} <= held

    def restored(self, result: PatchApplyResult) -> PatchApplyResult:
        """A restore is `rolled_back` only when the node reads exactly as the stored configuration: the differ
        cannot see all, and a secret cannot be put back or checked."""
        complete = not (result.changes or result.unrendered) and self.seen == self.restore
        result.outcome = PatchOutcome.rolled_back if complete else PatchOutcome.rollback_incomplete
        result.diff = "" if complete else text_diff(self.restore, self.seen)
        return result

    async def restore_failed(
        self,
        driver: NetworkElementDriver,
        session: Session,
        rendered: Diff,
        patch: str,
        skipped: list[PatchChange],
        before: str,
        error: Exception,
    ) -> FailedWithResult:
        """The restore stopped partway: what the node reads as now, if it can be read, and that it may be partly
        configured."""
        notes = ["The node may be partly configured."]
        tree = await self.left_by(driver, session)
        if tree is None:
            notes.append("It could not be read after the failure.")
        result = PatchApplyResult(
            outcome=PatchOutcome.rollback_incomplete,
            patch=driver.mask(patch),
            unrendered=skipped,
            diff=text_diff(self.restore, self.seen) if tree else "",
            before=before,
            touched=self.touched(rendered, tree),
        )
        return FailedWithResult(error, result, " ".join(notes))

    async def left_by(self, driver: NetworkElementDriver, session: Session) -> ComposedConfiguration | None:
        """The node as it reads now, or None if it cannot be read: what a failed push left."""
        try:
            return await self.observe(driver, session, ConfigReadReason.after_apply)
        except Exception as exc:
            log.error(f"Node {self.node.id}: could not read the node after the push failed ({type(exc).__name__})")
            return None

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
        paths = self.touched(pushed, None)  # by the plan's names until the node has been read
        patch = output = ""
        held: list[ComponentChange] = []
        left_out: list[ComponentChange] = []
        residual: list[ComponentChange] = []
        problem = None
        try:
            fresh = await self.observe(driver, session, ConfigReadReason.after_apply)
            paths = self.touched(pushed, fresh)
            diff = self.back(pushed.observed, fresh, paths)
            writable, held = self.without_secrets(driver, diff)
            patch, _, unrendered = self.render(driver, writable)
            left_out = unrendered.get_all_changes()
            if MASK in patch:  # safety net for the check above: never write a masked value
                raise RuntimeError("the rollback would write a masked value")
            if patch:
                output = await session.apply(patch)
                diff = self.back(
                    pushed.observed, await self.observe(driver, session, ConfigReadReason.after_apply), paths
                )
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
            before=self.stored_hash(before_text),
            touched=paths,
        )
        notes = ["The push was rolled back." if complete else problem or "The node does not read as before the push."]
        if problem:
            notes.append("The node may be partly configured.")
        if held or wrote_secret:
            notes.append("A secret cannot be restored or checked.")
        return FailedWithResult(error, result, " ".join(notes))

    @staticmethod
    def back(before: ComposedConfiguration, observed: ComposedConfiguration, paths: list[str]) -> Diff:
        """What differs at `paths` from `before`: what a rollback writes, the push's additions removed."""
        return ConfigDiffer().diff(desired_config=before, observed_config=observed).scoped(paths, prune=True)
