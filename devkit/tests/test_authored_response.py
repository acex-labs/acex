"""Who created an object, who last changed it, and when, as the response models carry it.

The backend fills the four fields; a response class that does not name them drops them from the answer without a
word, which is why every class that shows an object people manage is listed here.
"""

import pytest
from acex_devkit.models.asset import AssetClusterResponse, AssetClusterRowResponse, AssetResponse
from acex_devkit.models.base import AuthoredByResponse, AuthoredResponse
from acex_devkit.models.collection_agent import CollectionAgentResponse
from acex_devkit.models.contact import ContactResponse
from acex_devkit.models.credential import CredentialResponse
from acex_devkit.models.logical_node import LogicalNodeListResponse, LogicalNodeResponse, LogicalNodeRowResponse
from acex_devkit.models.management_connection import ManagementConnectionResponse
from acex_devkit.models.node_response import NodeInstance, NodeListItem
from acex_devkit.models.region import RegionResponse
from acex_devkit.models.site import SiteResponse
from acex_devkit.models.telemetry_agent import TelemetryAgentResponse

FOUR = {"created_by", "updated_by", "created_at", "updated_at"}
BY = {"created_by", "updated_by"}

#: What people manage: who and when.
AUTHORED = [
    SiteResponse,
    RegionResponse,
    ContactResponse,
    AssetResponse,
    AssetClusterResponse,
    AssetClusterRowResponse,
    LogicalNodeResponse,
    LogicalNodeListResponse,
    LogicalNodeRowResponse,
    CredentialResponse,
    ManagementConnectionResponse,
    CollectionAgentResponse,
    TelemetryAgentResponse,
]
#: A node instance keeps the time of its own, so it adds only who.
AUTHORED_BY = [NodeListItem, NodeInstance]


@pytest.mark.parametrize("response", AUTHORED, ids=lambda c: c.__name__)
def test_a_response_of_what_people_manage_carries_who_and_when(response):
    assert FOUR <= set(response.model_fields)


@pytest.mark.parametrize("response", AUTHORED_BY, ids=lambda c: c.__name__)
def test_a_response_of_a_node_carries_who(response):
    assert BY <= set(response.model_fields)


def test_the_fields_are_there_and_empty_for_a_row_that_has_none():
    # Rows from before the columns, and answers of a backend from before them.
    assert AuthoredResponse().model_dump() == dict.fromkeys(FOUR)
    assert AuthoredByResponse().model_dump() == dict.fromkeys(BY)
    assert SiteResponse(id=1, name="sto").model_dump()["created_by"] is None
