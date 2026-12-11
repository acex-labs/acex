"""Metrics: the catalog, the values of a label, and batches of queries. Read from InfluxDB 3; 503 without one."""

from acex.api import auth as _auth
from acex.constants import BASE_URL
from acex.metrics.service import MetricsService
from acex_devkit.models.metrics import LabelValues, MetricInfo, MetricsQueryRequest, MetricsQueryResponse
from fastapi import APIRouter, Depends, HTTPException, Query

_READ = Depends(_auth.require_permission("observability.metrics.read"))
_FILTER = Query(default=[], description="`label=value`, repeated: any value of one label, and every label")


class MetricsRoutes:
    def __init__(self, service: MetricsService):
        self.service = service

    def catalog(self) -> list[MetricInfo]:
        """Every metric that can be asked for, with its unit, kind and the labels a query may use."""
        return self.service.list_metrics()

    async def label_values(
        self,
        label: str,
        metric: str,
        start: str | None = None,
        filter: list[str] = _FILTER,
    ) -> LabelValues:
        """The values a label of a metric has had, the last 24 hours unless `start` says otherwise."""
        filters: dict[str, list[str]] = {}
        for item in filter:
            name, sep, value = item.partition("=")
            if not sep or not name:
                raise HTTPException(status_code=422, detail=f"a filter is `label=value`, not {item!r}")
            filters.setdefault(name, []).append(value)
        return await self.service.label_values(label, metric, start, filters)

    async def query(self, request: MetricsQueryRequest) -> MetricsQueryResponse:
        """A batch of queries, answered in the same order. A query that cannot be answered says why in its `error`;
        the others are answered all the same."""
        return await self.service.query(request)


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/observability/metrics", tags=["Metrics"], dependencies=[_READ])
    routes = MetricsRoutes(automation_engine.metrics)
    router.add_api_route("", routes.catalog, methods=["GET"], summary="List the metrics")
    router.add_api_route(
        "/labels/{label}/values", routes.label_values, methods=["GET"], summary="List the values of a label"
    )
    router.add_api_route("/query", routes.query, methods=["POST"], summary="Query metrics")
    return router
