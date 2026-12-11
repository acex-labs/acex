"""Oper — `/oper`: what the drivers last read from each node, one snapshot per node and kind."""

from __future__ import annotations

from acex_devkit.models.oper import OperKind, OperKindInfo, OperSnapshot, OperUpload, OperUploadResult
from pydantic import TypeAdapter

from acex_client.resources.base import ActionMixin, Resource, action

SNAPSHOT = TypeAdapter(OperSnapshot)
SNAPSHOTS = TypeAdapter(list[OperSnapshot])


class Oper(Resource, ActionMixin):
    """`kinds()` the kinds of state there are; `list()` the snapshots of one kind; `get()` one node's snapshot of a
    kind, AcexNotFoundError when it has none; `upload()` a snapshot, which replaces the node's one before it."""

    path = "/oper"
    response_model = None  # type: ignore
    list_model = None  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("GET", "")
    def kinds(self) -> list[OperKindInfo]: ...

    def list(
        self,
        kind: OperKind | str,
        node_id: int | list[int] | None = None,
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
    ) -> list[OperSnapshot]:
        params = {"node_id": node_id, "site": site, "region": region, "availability_zone": availability_zone}
        params = {name: value for name, value in params.items() if value is not None}
        data = self.rest.request("GET", f"{self.path}/{OperKind(kind)}", params=params or None)
        return SNAPSHOTS.validate_python(data or [])

    def get(self, kind: OperKind | str, node_id: int) -> OperSnapshot:
        return SNAPSHOT.validate_python(self.rest.request("GET", f"{self.path}/{OperKind(kind)}/{node_id}"))

    def upload(self, payload: OperUpload) -> OperUploadResult:
        data = self.rest.request("POST", f"{self.path}/snapshots", json=payload.model_dump(mode="json"))
        return OperUploadResult.model_validate(data)
