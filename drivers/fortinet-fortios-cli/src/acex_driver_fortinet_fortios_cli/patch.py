from acex_devkit.configdiffer import ComponentChange
from acex_devkit.drivers.mapper.patch import Patch


class FortinetFortiOSPatch(Patch):
    """The mapper's patch as FortiOS takes it. The mapper removes a component by negating its header with `no`; in
    FortiOS a `config` section stays, and what it holds is taken away with `unset`. An `edit` entry is removed with
    `delete`, which the first block that has entries has to add.

    A component that FortiOS has no `set` line for is listed as unrendered, not sent as an empty section."""

    def write(self, change: ComponentChange) -> None:
        # The mapper writes all of a component's lines when none of the changed attributes has one, which here would
        # send `set hostname` for a changed contact and never settle it.
        names = [attribute.attribute_name for attribute in change.changed_attributes]
        unwritable = names and not any(self.desired.has([*change.path, name]) for name in names)
        start, end = self.desired.span(change.path)
        if unwritable or not self.settings(self.desired, change.path, start, end):
            self.unrendered.append(change.path)
            return
        super().write(change)

    def inside_removed(self, change: ComponentChange, removed: list[ComponentChange]) -> bool:
        # No removal here takes what is nested along, so each component is unset for itself.
        return False

    def remove(self, change: ComponentChange) -> None:
        rendered = self.observed
        start, end = rendered.span(change.path)
        settings = self.settings(rendered, change.path, start, end)
        if not settings:
            self.unrendered.append(change.path)
            return
        context = rendered.context(start, end)
        if rendered.headed(start, end):
            context = [*context, rendered.lines[start]]
        self.blocks.append((context, [self.negate(line) for line in settings]))

    def negate(self, line: str) -> str:
        """`set name value` is taken away with `unset name`."""
        body = line.lstrip()
        return f"{line[: len(line) - len(body)]}unset {body.split()[1]}"

    @staticmethod
    def settings(rendered, path: list[str], start: int, end: int) -> list[str]:
        """The `set` lines that are the component's own."""
        return [rendered.lines[i] for i in rendered.own(path, start, end) if rendered.lines[i].lstrip()[:4] == "set "]
