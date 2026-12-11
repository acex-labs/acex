from acex.observability.registry import TelemetryRegistry
from acex.observability.renderers.grafana import datasources as ds_renderer
from acex.observability.renderers.grafana.dashboards import DASHBOARDS, Collected
from acex.observability.settings import InfluxDBSettings
from acex_devkit.models.telemetry_agent import InfluxDBVersion
from fastapi import HTTPException


class GrafanaRenderer:
    """
    Serves generated Grafana dashboards and datasource definitions. v0 is
    read-only (manual import) — later this gets a `reconcile()` companion
    that pushes via Grafana API.
    """

    def __init__(
        self,
        registry: TelemetryRegistry,
        influxdb_settings: InfluxDBSettings | None = None,
    ):
        self.registry = registry
        self.influxdb_settings = influxdb_settings

    def readable(self) -> bool:
        """Whether there is an InfluxDB 3 for the dashboards to read: without one every panel would fail."""
        output = self.influxdb_settings.primary_output if self.influxdb_settings else None
        return output is not None and output.version == InfluxDBVersion.v3

    def list_dashboards(self) -> list[dict]:
        """The dashboards worth having: those of which something is collected, with an InfluxDB 3 to read it from.
        A dashboard that is not listed is not synced into Grafana, and is removed from it if it was."""
        if not self.readable():
            return []
        collected = Collected(self.registry.collected())
        return [{"uid": d.uid, "title": d.title} for d in DASHBOARDS.values() if d.offered(collected)]

    def get_dashboard(self, uid: str) -> dict:
        dashboard = DASHBOARDS.get(uid)
        if dashboard is None:
            raise HTTPException(status_code=404, detail=f"Dashboard '{uid}' not found")
        if not self.readable():
            raise HTTPException(
                status_code=404,
                detail=f"Dashboard '{uid}' reads InfluxDB 3, and none is configured: set ACEX_INFLUXDB_URL.",
            )
        rendered = dashboard.render(Collected(self.registry.collected()))
        if rendered is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Dashboard '{uid}' shows nothing that is collected: no telemetry agent collects what it shows. "
                    "Grant an agent a capability, for nodes with a binding of its metrics."
                ),
            )
        return rendered

    def list_datasources(self) -> list[dict]:
        if self.influxdb_settings is None:
            return []
        return ds_renderer.list_datasources(self.influxdb_settings)

    def get_datasource(self, uid: str) -> dict:
        if self.influxdb_settings is None:
            raise HTTPException(status_code=404, detail="No InfluxDB settings configured")
        result = ds_renderer.find_datasource(self.influxdb_settings, uid)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Datasource '{uid}' not found")
        return result
