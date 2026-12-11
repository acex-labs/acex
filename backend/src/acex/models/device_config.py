from datetime import UTC, datetime

from acex_devkit.models.codec_result import ParseMetadata
from acex_devkit.models.composed_configuration import ComposedConfiguration
from acex_devkit.models.config_snapshot import ConfigReadReason
from pydantic import BaseModel
from sqlalchemy import Text
from sqlmodel import Column, Field, SQLModel


class DeviceConfigBase(SQLModel):
    node_instance_id: str = Field(index=True)
    content: str = Field(sa_column=Column(Text))


class DeviceConfig(DeviceConfigBase):
    """A configuration as uploaded, with why it was read."""

    reason: ConfigReadReason = ConfigReadReason.collection
    job_id: int | None = None


class StoredDeviceConfig(DeviceConfigBase, table=True):
    __tablename__ = "device_config"
    id: int | None = Field(default=None, primary_key=True)
    hash: str = Field(index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True)
    last_collected_at: datetime | None = Field(default=None)
    #: Where the change to this configuration came from: `apply`, `shadow`, or `initial` for a node's first.
    source: str | None = Field(default=None)
    #: The job that applied it, for a change of the intent flow, and who ordered that job.
    job_id: int | None = Field(default=None)
    actor: str | None = Field(default=None)


class DeviceConfigResponse(BaseModel):
    """Response with either rendered (string) or parsed (ComposedConfiguration) content"""

    node_instance_id: str
    content: str | ComposedConfiguration
    hash: str
    created_at: datetime
    last_collected_at: datetime | None = None
    metadata: ParseMetadata | None = None  # parsed only: which lines became which component, and which didn't
