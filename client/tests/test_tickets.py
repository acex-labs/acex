"""Tickets — `client.tickets`."""

import json

import pytest
import respx
from acex_client.auth import BearerTokenAuth, NullAuthProvider
from acex_client.http import RestClient
from acex_client.resources.tickets import Tickets
from acex_devkit.models.ticket_notification import TicketNotificationRule
from acex_devkit.tickets import TicketCommentCreate, TicketFinish, TicketOutcome, TicketReport
from httpx import Response

API = "http://test/api/v1"

TICKET = {
    "id": "42",
    "title": "BGP down on r1",
    "status": "open",
    "priority": "high",
    "requester": {"kind": "system", "name": "alertmanager", "ref": "alertmanager"},
    "created_at": "2027-01-01T10:00:00Z",
    "updated_at": "2027-01-01T10:00:00Z",
    "source": "alertmanager",
}


@pytest.fixture
def tickets():
    return Tickets(RestClient(API, NullAuthProvider()))


@respx.mock
def test_query_asks_for_a_view(tickets):
    route = respx.get(f"{API}/tickets").mock(return_value=Response(200, json={"items": [TICKET], "next_cursor": None}))
    page = tickets.query(view="open")
    assert page.items[0].id == "42" and route.calls[0].request.url.params["view"] == "open"


@respx.mock
def test_report_sends_what_a_machine_saw(tickets):
    route = respx.post(f"{API}/tickets/reports").mock(return_value=Response(201, json=TICKET))
    tickets.report(payload=TicketReport(title="BGP down on r1", fingerprint="abc", source="alertmanager"))
    sent = json.loads(route.calls[0].request.content)
    assert sent["fingerprint"] == "abc" and sent["source"] == "alertmanager"


@respx.mock
def test_comment_goes_to_the_ticket(tickets):
    event = {"id": "7", "kind": "comment", "at": "2027-01-01T10:05:00Z", "author": TICKET["requester"], "text": "On it"}
    respx.post(f"{API}/tickets/42/comments").mock(return_value=Response(201, json=event))
    assert tickets.comment(id="42", payload=TicketCommentCreate(text="On it")).text == "On it"


@respx.mock
def test_the_notification_rules_are_replaced_as_a_list(tickets):
    route = respx.put(f"{API}/tickets/notification_rules").mock(
        return_value=Response(200, json=[{"destination_id": 3, "destination_name": "noc"}])
    )
    [rule] = tickets.set_notification_rules(payload=[TicketNotificationRule(destination_id=3)])
    assert rule.destination_name == "noc" and json.loads(route.calls[0].request.content)[0]["destination_id"] == 3


@respx.mock
def test_an_agent_finishes_its_turn_with_its_own_token():
    tickets = Tickets(RestClient(API, BearerTokenAuth("agent-token")))
    route = respx.post(f"{API}/tickets/42/finish").mock(
        return_value=Response(200, json={**TICKET, "status": "waiting"})
    )
    ticket = tickets.finish(id="42", payload=TicketFinish(outcome=TicketOutcome.waiting, comment="1. Which uplink?"))
    request = route.calls[0].request
    assert ticket.status == "waiting" and request.headers["Authorization"] == "Bearer agent-token"
    assert json.loads(request.content) == {"outcome": "waiting", "comment": "1. Which uplink?"}
