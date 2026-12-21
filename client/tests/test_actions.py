"""Tests for @action decorator on Resource subclasses via respx."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
import respx
from acex_client.auth import NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.base import (
    ActionMixin,
    GetMixin,
    ListMixin,
    Resource,
    _serialize_body,
    action,
    stream,
)
from acex_client.resources.cve import Cves
from acex_devkit.models.agent_manifest import AckResult, CollectionAgentManifest
from acex_devkit.models.collection_agent import (
    CollectionAgentAck,
    CollectionAgentResponse,
)
from acex_devkit.models.cve import (
    CveApiKeyUpdate,
    CveCreate,
    CveEventResponse,
    CveListItem,
    CveResponse,
    CveStateUpdate,
    CveSyncData,
    CveTargetCreate,
    CveTargetSynced,
)
from httpx import Response
from pydantic import BaseModel


class CollectionAgents(Resource, GetMixin, ListMixin, ActionMixin):
    path = "/inventory/collection_agents"
    response_model = CollectionAgentResponse
    list_model = CollectionAgentResponse
    create_model = CollectionAgentResponse
    update_model = CollectionAgentResponse

    @action("POST", "{id}/ack")
    def ack(self, id: int, payload: CollectionAgentAck) -> AckResult: ...

    @action("GET", "{id}/manifest")
    def manifest(self, id: int) -> CollectionAgentManifest: ...


@pytest.fixture
def rest():
    r = RestClient("http://test/api/v1", NullAuthProvider(), timeout=5.0)
    try:
        yield r
    finally:
        r.close()


@respx.mock
def test_action_with_body(rest):
    route = respx.post("http://test/api/v1/inventory/collection_agents/1/ack").mock(
        return_value=Response(200, json={"id": 1, "acked_revision": 5, "acked_at": "2024-01-01T00:00:00"})
    )
    result = CollectionAgents(rest).ack(id=1, payload=CollectionAgentAck(config_revision=5))
    assert route.called
    assert result.id == 1
    assert result.acked_revision == 5


def test_shared_action_serializer_preserves_python_mode():
    class Payload(BaseModel):
        timestamp: datetime
        optional: str | None = None

    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    payload = Payload(timestamp=timestamp)

    assert _serialize_body(payload) == {"timestamp": timestamp}
    assert _serialize_body([payload]) == [{"timestamp": timestamp}]


@respx.mock
def test_action_with_path_substitution(rest):
    respx.get("http://test/api/v1/inventory/collection_agents/2/manifest").mock(
        return_value=Response(
            200,
            json={
                "agent_id": 2,
                "name": "agent-2",
                "config_revision": 3,
                "interval_seconds": 60,
                "enabled": True,
                "targets": [],
            },
        )
    )
    result = CollectionAgents(rest).manifest(id=2)
    assert result.agent_id == 2
    assert result.name == "agent-2"
    assert result.targets == []


LIST_ITEM = {
    "id": 3,
    "cve_id": "CVE-2026-1234",
    "applicability": "affected",
    "affected_assets": 2,
    "state": {"status": "new"},
}


@respx.mock
def test_cve_sync_and_bulk_create_actions(rest):
    sync = respx.post("http://test/api/v1/cves/sync").mock(
        return_value=Response(
            202,
            json={
                "id": 18,
                "type": "acex.cve.sync",
                "data": {"targets": None},
                "state": "queued",
                "created_by": "alice",
                "created_at": "2026-01-01T00:00:00Z",
            },
        )
    )
    bulk_create = respx.post("http://test/api/v1/cves/bulk").mock(return_value=Response(200, json=[LIST_ITEM]))
    cves = Cves(rest)

    published = datetime(2026, 1, 1, tzinfo=UTC)
    last_modified = datetime(2026, 1, 2, tzinfo=UTC)
    job = cves.sync(payload=CveSyncData(targets=["cpe:2.3:o:cisco:ios_xe"]))
    synced = respx.put("http://test/api/v1/cves/targets/synced").mock(return_value=Response(204))
    cves.target_synced(payload=CveTargetSynced(cpe="cpe:2.3:o:cisco:ios_xe", synced_at=last_modified))
    created = cves.bulk_create(
        payload=[CveCreate(cve_id="CVE-2026-1234", published=published, last_modified=last_modified)]
    )

    assert json.loads(sync.calls.last.request.content) == {"targets": ["cpe:2.3:o:cisco:ios_xe"]}
    assert job.type == "acex.cve.sync"
    assert json.loads(synced.calls.last.request.content) == {
        "cpe": "cpe:2.3:o:cisco:ios_xe",
        "synced_at": "2026-01-02T00:00:00+00:00",
    }
    sent = json.loads(bulk_create.calls.last.request.content)[0]
    assert (sent["published"], sent["last_modified"]) == ("2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00")
    assert isinstance(created[0], CveListItem)
    assert created[0].affected_assets == 2


@respx.mock
def test_cve_query_returns_a_paginated_result(rest):
    route = respx.get("http://test/api/v1/cves").mock(
        return_value=Response(200, json={"items": [LIST_ITEM], "total": 7, "limit": 1, "offset": 2})
    )

    result = Cves(rest).query(limit=1, offset=2, applicability="affected")

    assert dict(route.calls.last.request.url.params) == {"applicability": "affected", "limit": "1", "offset": "2"}
    assert isinstance(result.items[0], CveListItem)
    assert (result.total, result.limit, result.offset) == (7, 1, 2)


@respx.mock
def test_cve_state_targets_and_events_actions(rest):
    response = {**LIST_ITEM, "created_at": "2026-01-01T00:00:00Z", "state": {"assessment": "exception"}}
    state = respx.put("http://test/api/v1/cves/3/state").mock(return_value=Response(200, json=response))
    respx.get("http://test/api/v1/cves/targets").mock(
        return_value=Response(200, json=[{"cpe": "cpe:2.3:o:cisco:ios_xe", "vendor": "cisco", "os": "cisco_iosxe"}])
    )
    respx.get("http://test/api/v1/cves/3/events").mock(
        return_value=Response(
            200,
            json=[
                {
                    "id": 1,
                    "source": "audit",
                    "at": "2026-01-01T00:00:00Z",
                    "actor": "alice",
                    "kind": "cve.state.set",
                    "message": "set",
                }
            ],
        )
    )
    cves = Cves(rest)

    update = CveStateUpdate(assessment="exception", rationale="lab only", valid_until=date(2027, 1, 1))
    updated = cves.set_state(cve_id=3, payload=update)

    assert json.loads(state.calls.last.request.content) == {
        "assessment": "exception",
        "rationale": "lab only",
        "valid_until": "2027-01-01",
    }
    assert isinstance(updated, CveResponse)
    assert [t.cpe for t in cves.targets()] == ["cpe:2.3:o:cisco:ios_xe"]
    assert isinstance(cves.events(cve_id=3)[0], CveEventResponse)


@respx.mock
def test_cve_target_actions(rest):
    added = respx.post("http://test/api/v1/cves/targets").mock(
        return_value=Response(
            201, json={"cpe": "cpe:2.3:o:cisco:ios_xe_sd-wan", "source": "manual", "vendor": "cisco", "added_by": "al"}
        )
    )
    removed = respx.delete("http://test/api/v1/cves/targets").mock(return_value=Response(204))
    cves = Cves(rest)

    target = cves.add_target(payload=CveTargetCreate(cpe="cpe:2.3:o:cisco:ios_xe_sd-wan"))
    cves.remove_target(cpe="cpe:2.3:o:cisco:ios_xe_sd-wan")

    assert json.loads(added.calls.last.request.content) == {"cpe": "cpe:2.3:o:cisco:ios_xe_sd-wan"}
    assert (target.source, target.added_by) == ("manual", "al")
    assert removed.calls.last.request.url.params["cpe"] == "cpe:2.3:o:cisco:ios_xe_sd-wan"


@respx.mock
@pytest.mark.parametrize("key", ["test-nvd-key", None])
def test_cve_api_key_action_returns_a_json_string_or_none(rest, key):
    route = respx.get("http://test/api/v1/cves/api_key").mock(
        return_value=Response(200, content="null" if key is None else '"test-nvd-key"')
    )
    cves = Cves(rest)
    assert cves.api_key.rest is rest
    assert cves.api_key.get() == key
    assert route.called


@respx.mock
def test_cve_api_key_save_and_delete_actions(rest):
    save = respx.put("http://test/api/v1/cves/api_key").mock(return_value=Response(204))
    delete = respx.delete("http://test/api/v1/cves/api_key").mock(return_value=Response(204))
    cves = Cves(rest)

    assert cves.api_key.update(payload=CveApiKeyUpdate(api_key="test-nvd-key")) is None
    assert save.calls.last.request.content == b'{"api_key":"test-nvd-key"}'
    assert cves.api_key.delete() is None
    assert delete.called


@respx.mock
def test_action_via_live_instance(rest):
    # Bind the action to a fetched resource and verify it calls with parent id.
    respx.get("http://test/api/v1/inventory/collection_agents/3").mock(
        return_value=Response(
            200,
            json={
                "id": 3,
                "name": "agent-3",
                "config_revision": 1,
                "acked_revision": 0,
            },
        )
    )
    route = respx.post("http://test/api/v1/inventory/collection_agents/3/ack").mock(
        return_value=Response(200, json={"id": 3, "acked_revision": 2, "acked_at": "2024-01-01"})
    )
    agent = CollectionAgents(rest).get(3)
    result = agent.ack(payload=CollectionAgentAck(config_revision=2))
    assert route.called
    assert result.acked_revision == 2


@respx.mock
def test_stream_yields_data_lines(rest):
    body = b"event: token\ndata: Hello\n\nevent: token\ndata:  world\n\n"
    respx.post("http://test/api/v1/ai_ops/ai/ask/").mock(
        return_value=Response(200, content=body, headers={"content-type": "text/event-stream"})
    )

    class Ai(Resource):
        path = "/ai_ops/ai"
        response_model = None  # type: ignore

        @stream("POST", "ask/")
        def ask(self, question: str) -> Iterator[str]: ...

    chunks = list(Ai(rest).ask(question="hello"))
    assert chunks == ["Hello", "world"]
