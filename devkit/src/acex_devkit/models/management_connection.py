from enum import StrEnum

from pydantic import BaseModel

from acex_devkit.models.base import AuthoredResponse, PersistedResponse


class ConnectionType(StrEnum):
    ssh = "ssh"
    telnet = "telnet"


class ManagementConnectionBase(BaseModel):
    primary: bool = True
    connection_type: ConnectionType = ConnectionType.ssh
    target_ip: str | None = None


class ManagementConnectionCreate(ManagementConnectionBase):
    node_id: int


class ManagementConnectionUpdate(BaseModel):
    primary: bool | None = None
    connection_type: ConnectionType | None = None
    target_ip: str | None = None


class ManagementConnectionResponse(PersistedResponse, ManagementConnectionBase, AuthoredResponse):
    node_id: int


# Kept for backward compatibility
ManagementConnection = ManagementConnectionResponse
