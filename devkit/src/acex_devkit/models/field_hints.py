"""Markers that say what a model field takes, for the ConfigMap docs.

They go in `Annotated[...]` on a field. They change nothing about validation or serialization: a value outside the
hint is still accepted, because the drivers are more forgiving than the hint (`RAPID_PVST` is read as `rapid-pvst`).
The component catalog reads them to fill the Values column of the docs page.

    mode: Annotated[AttributeValue[str] | None, Allowed("rapid-pvst", "pvst", "mst")] = None
    hold_count: Annotated[AttributeValue[int] | None, ValueRange(1, 10)] = None

Use a `Literal` or an `Enum` instead when the field should reject other values.
"""

from dataclasses import dataclass


class Allowed:
    """The values a field is documented to take."""

    __slots__ = ("values",)

    def __init__(self, *values: str | int):
        self.values = tuple(str(v) for v in values)

    def __repr__(self) -> str:
        return f"Allowed{self.values!r}"


@dataclass(frozen=True)
class ValueRange:
    """The range a number field is documented to take, both ends included."""

    minimum: int
    maximum: int
