"""
A Grafana without a persistent database is empty after every restart. The sync agent has to notice and put the
dashboards back, although what ACEX describes has not changed.

Grafana and the API are replaced by memory; the agent's own reconcile runs.
"""

from types import SimpleNamespace

import pytest
from acex_grafana_sync.agent import GrafanaAgent

BOARDS = {"acex-icmp": {"uid": "acex-icmp", "title": "ICMP"}, "acex-snmp": {"uid": "acex-snmp", "title": "SNMP"}}
SOURCE = {"uid": "acex-influxdb-0", "name": "influx"}


class _Grafana:
    base = "http://grafana"

    def __init__(self):
        self.writes = 0
        self.empty()

    def empty(self):
        self.folders, self.datasources, self.dashboards = set(), set(), {}

    def ensure_folder(self, uid, title):
        self.folders.add(uid)

    def datasource_exists(self, uid):
        return uid in self.datasources

    def create_datasource(self, body):
        self.datasources.add(body["uid"])

    def update_datasource(self, body):
        assert body["uid"] in self.datasources

    def dashboard_folder(self, uid):
        return self.dashboards.get(uid)

    def upsert_dashboard(self, dashboard, folder_uid):
        assert folder_uid in self.folders
        self.writes += 1
        self.dashboards[dashboard["uid"]] = folder_uid

    def list_dashboards_in_folder(self, folder_uid):
        return [{"uid": uid} for uid, folder in self.dashboards.items() if folder == folder_uid]

    def delete_dashboard(self, uid):
        del self.dashboards[uid]


def _request(method, path):
    if path.endswith("/datasources"):
        return [{"uid": SOURCE["uid"]}]
    if path.endswith("/dashboards"):
        return [{"uid": uid} for uid in BOARDS]
    return dict(SOURCE) if "/datasources/" in path else dict(BOARDS[path.rsplit("/", 1)[1]])


@pytest.fixture
def grafana():
    return _Grafana()


@pytest.fixture
def agent(grafana):
    client = SimpleNamespace(api_url="http://api/api/v1", rest=SimpleNamespace(request=_request))
    return GrafanaAgent(client, grafana)


def test_nothing_is_written_while_grafana_holds_what_was_synced(agent, grafana):
    agent._reconcile_once()
    agent._reconcile_once()

    assert grafana.writes == len(BOARDS)


@pytest.mark.parametrize(
    "lose",
    [
        lambda grafana: grafana.empty(),
        lambda grafana: grafana.dashboards.pop("acex-snmp"),
        lambda grafana: grafana.datasources.clear(),
    ],
    ids=["emptied", "one dashboard deleted", "datasource gone"],
)
def test_what_grafana_lost_is_put_back(agent, grafana, lose):
    agent._reconcile_once()
    lose(grafana)
    agent._reconcile_once()

    assert grafana.dashboards == {uid: "acex" for uid in BOARDS}
    assert grafana.datasources == {SOURCE["uid"]}


def test_a_dashboard_another_folder_owns_is_not_written_every_round(agent, grafana):
    grafana.dashboards["acex-snmp"] = "someone-else"
    agent._reconcile_once()
    agent._reconcile_once()

    assert grafana.writes == 1
    assert grafana.dashboards["acex-snmp"] == "someone-else"
