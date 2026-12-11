"""Metrics — `/observability/metrics`: the catalog, the values of a label, and queries over time series."""

from __future__ import annotations

from acex_devkit.models.metrics import (
    LabelValues,
    MetricInfo,
    MetricQuery,
    MetricsQueryRequest,
    MetricsQueryResponse,
)

from acex_client.resources.base import ActionMixin, Resource, action


class Metrics(Resource, ActionMixin):
    """`list()` the catalog; `label_values()` the values a label may be filtered on; `query()` a batch of queries.

    A query that fails has its `error` in its result, and the others still answer. The batch as a whole fails only
    when the server has no metric store (AcexServerError, 503).
    """

    path = "/observability/metrics"
    response_model = MetricInfo  # type: ignore
    list_model = MetricInfo  # type: ignore
    create_model = None  # type: ignore
    update_model = None  # type: ignore

    @action("GET", "")
    def list(self) -> list[MetricInfo]: ...

    def label_values(
        self,
        label: str,
        metric: str | None = None,
        start: str | None = None,
        filter: dict[str, list[str]] | None = None,
    ) -> LabelValues:
        """The values `label` has had since `start` (the server's default is the last 24 hours), for one metric and
        within `filter`, which takes the values of a label as a query does."""
        params = {"metric": metric, "start": start}
        params["filter"] = [f"{name}={value}" for name, values in (filter or {}).items() for value in values]
        params = {name: value for name, value in params.items() if value}
        data = self.rest.request("GET", f"{self.path}/labels/{label}/values", params=params or None)
        return LabelValues.model_validate(data)

    def query(self, *queries: MetricQuery | dict) -> MetricsQueryResponse:
        """Answer each query, in the order given."""
        request = MetricsQueryRequest(queries=list(queries))
        data = self.rest.request("POST", f"{self.path}/query", json=request.model_dump(mode="json", exclude_none=True))
        return MetricsQueryResponse.model_validate(data)
