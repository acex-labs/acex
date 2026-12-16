from acex_devkit.configdiffer import ComponentChange
from acex_devkit.drivers.mapper.patch import Patch


class FortinetFortiOSPatch(Patch):
    """The mapper's patch as FortiOS takes it. Only what is added or changed is written. The mapper removes a component
    by negating its header with `no`, which FortiOS does not have, so every removal is listed as unrendered.

    A component that FortiOS has no `set` line for is listed as unrendered too, not sent as an empty section."""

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
        # Nothing is removed, so nothing takes what is nested along: each component is listed for itself.
        return False

    def remove(self, change: ComponentChange) -> None:
        # `unset` puts a setting back to its factory default, which a read then shows: an unset hostname reads back
        # as the model name, so the node would never match.
        self.unrendered.append(change.path)

    @staticmethod
    def settings(rendered, path: list[str], start: int, end: int) -> list[str]:
        """The `set` lines that are the component's own."""
        return [rendered.lines[i] for i in rendered.own(path, start, end) if rendered.lines[i].lstrip()[:4] == "set "]
