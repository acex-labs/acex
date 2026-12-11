from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

from acex_devkit.models.composed_configuration import ComposedConfiguration


class ConfigOutput(StrEnum):
    PARSED = "parsed"
    RENDERED = "rendered"


class ConfigReadReason(StrEnum):
    """Why a configuration was read, which tells where a change it shows came from."""

    #: Collected on the agent's schedule: a change it finds was made outside the intent flow.
    collection = "collection"
    #: Read by the intent flow before it changes anything: a change it finds was made outside it.
    before_apply = "before_apply"
    #: Read by the intent flow after it applied a patch: the change it finds is that patch.
    after_apply = "after_apply"


class ConfigChangeSource(StrEnum):
    """Where a change of a node's configuration came from."""

    #: The intent flow: a patch applied by a job.
    apply = "apply"
    #: Anything else: commands, or changes on the device itself.
    shadow = "shadow"
    #: The node's first configuration: nothing it changed from.
    initial = "initial"


class DeviceConfigUpload(BaseModel):
    content: str
    reason: ConfigReadReason = ConfigReadReason.collection
    #: The job that read it, for a read of the intent flow.
    job_id: int | None = None


class ConfigSnapshotListItem(BaseModel):
    id: int
    hash: str
    created_at: datetime
    last_collected_at: datetime | None = None
    #: Where the change to this configuration came from, for those stored since it is told.
    source: ConfigChangeSource | None = None
    job_id: int | None = None
    actor: str | None = None
    node_instance_id: str


class ConfigSnapshotDetail(BaseModel):
    """Latest or specific observed config for a node instance.

    Returned by `GET .../observed/latest` and `GET .../observed/{config_id}`.
    The client transparently base64-decodes string content before returning;
    callers always receive plain text.

    `created_at` is when this configuration was first seen, `last_collected_at`
    the last time the node was polled and still had it. It is empty for a
    configuration stored before the field existed, until the node is polled again.
    """

    node_instance_id: str
    content: str | ComposedConfiguration
    hash: str
    created_at: datetime
    last_collected_at: datetime | None = None


class ConfigDiffSide(BaseModel):
    hash: str
    created_at: datetime | None = None


class ConfigDiffEntry(BaseModel):
    """One row in a unified diff between two observed configs."""

    type: str  # "equal" | "add" | "remove"
    line_a: int | None = None
    line_b: int | None = None
    text: str


class ConfigDiffStats(BaseModel):
    added: int = 0
    removed: int = 0
    equal: int = 0


class ConfigDiffResult(BaseModel):
    """Result of `GET .../observed/diff?a=&b=`."""

    config_a: ConfigDiffSide
    config_b: ConfigDiffSide
    diff: list[ConfigDiffEntry] = []
    stats: ConfigDiffStats = ConfigDiffStats()


class ConfigChangeListItem(BaseModel):
    """One row in `GET /operations/configuration/changes`."""

    id: int
    node_instance_id: str
    hostname: str | None = None
    site: str | None = None
    role: str | None = None
    hash: str
    created_at: datetime
    previous_hash: str | None = None
    previous_created_at: datetime | None = None


class ConfigChangeListResult(BaseModel):
    """Paginated list of config changes."""

    items: list[ConfigChangeListItem] = []
    total: int = 0
    limit: int = 100
    offset: int = 0
