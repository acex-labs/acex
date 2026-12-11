"""Datasources follow what ACEX renders: created when missing, replaced when they exist."""

from types import SimpleNamespace

from acex_grafana_sync.agent import GrafanaAgent

SQL = {"uid": "acex-influxdb-0", "name": "ACEX InfluxDB", "type": "influxdb", "jsonData": {"version": "SQL"}}


class Grafana:
    """A Grafana that holds the datasources given, and records what it is asked to do."""

    base = "http://grafana"

    def __init__(self, *uids: str):
        self.uids = set(uids)
        self.created: list[dict] = []
        self.updated: list[dict] = []

    def datasource_exists(self, uid: str) -> bool:
        return uid in self.uids

    def create_datasource(self, body: dict) -> dict:
        self.created.append(body)
        self.uids.add(body["uid"])
        return {}

    def update_datasource(self, body: dict) -> dict:
        self.updated.append(body)
        return {}


def agent(grafana: Grafana) -> GrafanaAgent:
    return GrafanaAgent(SimpleNamespace(api_url="http://acex/api/v1"), grafana, prune_dashboards=False)


def test_a_missing_datasource_is_created():
    grafana = Grafana()

    assert agent(grafana)._apply({"datasources": [SQL], "dashboards": []})
    assert grafana.created == [SQL] and grafana.updated == []


def test_an_existing_datasource_is_replaced_by_what_acex_renders():
    """An older ACEX made it InfluxQL; the dashboards now read SQL, so it must follow."""
    grafana = Grafana("acex-influxdb-0")

    assert agent(grafana)._apply({"datasources": [SQL], "dashboards": []})
    assert grafana.updated == [SQL] and grafana.created == []
