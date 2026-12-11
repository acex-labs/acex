from datetime import UTC, datetime

from sqlalchemy import JSON, Column, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

_JSON = JSON().with_variant(JSONB(), "postgresql")


class OperSnapshotRow(SQLModel, table=True):
    """The latest operational state of one kind that a collector read from a node, replaced by the next one."""

    __tablename__ = "oper_snapshot"
    __table_args__ = (UniqueConstraint("node_id", "kind", name="uq_oper_snapshot_node_kind"),)

    id: int | None = Field(default=None, primary_key=True)
    node_id: int = Field(sa_column=Column(Integer, ForeignKey("node.id", ondelete="CASCADE"), nullable=False))
    kind: str = Field(index=True)
    #: When the state was last read; it moves on when the next read finds the same.
    collected_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    #: When the state last changed.
    changed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    hash: str
    data: dict | list = Field(sa_column=Column(_JSON, nullable=False))
