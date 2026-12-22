from acex.api import auth as _auth
from acex.constants import BASE_URL
from fastapi import APIRouter, Depends

_READ = Depends(_auth.require_permission("observability.read"))


def create_router(automation_engine):
    router = APIRouter(prefix=f"{BASE_URL}/observability")
    tags = ["Observability"]

    grafana = automation_engine.inventory.grafana_renderer
    influxdb_settings = automation_engine.influxdb_settings

    @router.get(
        "/outputs",
        tags=tags,
        summary="Show configured backend-default InfluxDB output groups (secrets redacted)",
        dependencies=[_READ],
    )
    async def get_outputs():
        return {"groups": influxdb_settings.redacted()}

    router.add_api_route(
        "/grafana/dashboards",
        grafana.list_dashboards,
        methods=["GET"],
        tags=tags,
        summary="List available generated Grafana dashboards",
        dependencies=[_READ],
    )
    router.add_api_route(
        "/grafana/dashboards/{uid}",
        grafana.get_dashboard,
        methods=["GET"],
        tags=tags,
        summary="Get a generated Grafana dashboard JSON (manual import format)",
        dependencies=[_READ],
    )
    router.add_api_route(
        "/grafana/datasources",
        grafana.list_datasources,
        methods=["GET"],
        tags=tags,
        summary="List Grafana datasource definitions derived from backend-default InfluxDB outputs",
        dependencies=[_READ],
    )
    router.add_api_route(
        "/grafana/datasources/{uid}",
        grafana.get_datasource,
        methods=["GET"],
        tags=tags,
        summary="Get a Grafana datasource creation body (POST to /api/datasources)",
        # The definition holds the login to InfluxDB, which is what the Grafana sync gives to Grafana.
        dependencies=[Depends(_auth.require_permission("observability.secrets.reveal"))],
    )

    return router
