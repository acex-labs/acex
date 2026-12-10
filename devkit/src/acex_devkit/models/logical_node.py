from typing import Any

from pydantic import BaseModel, Field

from acex_devkit.models.base import AuthoredResponse, PersistedResponse
from acex_devkit.models.composed_configuration import ComposedConfiguration


class LogicalNodeBase(BaseModel):
    hostname: str = Field(default="R1")
    role: str = Field(default="core")
    site: str | None = Field(default=None)
    sequence: int | None = Field(default=None)


class LogicalNodeCreate(LogicalNodeBase):
    pass


class LogicalNodeUpdate(BaseModel):
    hostname: str | None = None
    role: str | None = None
    site: str | None = None
    sequence: int | None = None


class LogicalNodeRowResponse(PersistedResponse, LogicalNodeBase, AuthoredResponse):
    """The logical node itself, as create and edit return it, without the region and zone that a read looks up."""


class LogicalNodeListResponse(PersistedResponse, LogicalNodeBase, AuthoredResponse):
    #: The region of the node's site, directly or through its availability zone.
    region: str | None = None
    availability_zone: str | None = None


class LogicalNodeResponse(PersistedResponse, LogicalNodeBase, AuthoredResponse):
    #: The region of the node's site, directly or through its availability zone.
    region: str | None = None
    availability_zone: str | None = None


class LogicalNodeConfigResponse(PersistedResponse, LogicalNodeBase):
    configuration: ComposedConfiguration
    meta_data: dict[str, Any] = {}
    #: The region of the node's site, directly or through its availability zone.
    region: str | None = None
    availability_zone: str | None = None
