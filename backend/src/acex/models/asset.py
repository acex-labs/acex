import hashlib

from acex.models.authorship import Authored
from acex.utils.identity import key_expr
from acex_devkit.models.asset import (
    Asset as AssetSchema,
)
from acex_devkit.models.asset import (
    AssetClusterAssetResponse,
    AssetClusterCreate,
    AssetClusterResponse,
    AssetClusterUpdate,
    AssetResponse,
    AssetUpdate,
)
from acex_devkit.models.asset import (
    AssetClusterBase as AssetClusterSchema,
)
from sqlalchemy import Index, column, event
from sqlmodel import Field, Relationship, SQLModel


class Ned(SQLModel, table=True):
    name: str = Field(default="cisco_ios_ssh", primary_key=True)
    version: str = Field(default="0.0.1")


class AssetBase(AssetSchema, SQLModel):
    id: int | None = Field(default=None, primary_key=True)


class AssetClusterLink(SQLModel, table=True):
    asset_id: int = Field(foreign_key="asset.id", primary_key=True)
    cluster_id: int = Field(foreign_key="assetcluster.id", primary_key=True)
    order: int = Field(default=0)


class Asset(AssetBase, Authored, table=True):
    # Unique serial number, ignoring case and padding. Created by a migration only when the data is clean.
    __table_args__ = (Index("uq_asset_serial_number_norm", key_expr(column("serial_number")), unique=True),)

    #: What CVEs are matched against, as a hash: changes with the vendor, OS, OS version or hardware model.
    platform_hash: str | None = Field(default=None, index=True)

    clusters: list["AssetCluster"] = Relationship(back_populates="assets", link_model=AssetClusterLink)

    @staticmethod
    def platform_digest(vendor, os, os_version, hardware_model) -> str:
        """The hash of a platform. A migration that fills in `platform_hash` hashes the same way."""
        text = "\n".join(str(value) if value is not None else "" for value in (vendor, os, os_version, hardware_model))
        return hashlib.sha256(text.encode()).hexdigest()

    @classmethod
    def hash_platform(cls, mapper, connection, target) -> None:
        target.platform_hash = cls.platform_digest(target.vendor, target.os, target.os_version, target.hardware_model)


class AssetClusterBase(AssetClusterSchema, SQLModel):
    pass


class AssetCluster(AssetClusterBase, Authored, table=True):
    id: int | None = Field(default=None, primary_key=True)

    assets: list[Asset] = Relationship(back_populates="clusters", link_model=AssetClusterLink)


def _trim_ned_id(mapper, connection, target) -> None:
    """A driver name with a space around it matches no driver, so it is stored without."""
    if isinstance(target.ned_id, str):
        target.ned_id = target.ned_id.strip() or None


for _model in (Asset, AssetCluster):
    for _write in ("before_insert", "before_update"):
        event.listen(_model, _write, _trim_ned_id)
for _write in ("before_insert", "before_update"):
    event.listen(Asset, _write, Asset.hash_platform)


__all__ = [
    "Ned",
    "AssetBase",
    "AssetClusterLink",
    "Asset",
    "AssetClusterBase",
    "AssetCluster",
    "AssetResponse",
    "AssetUpdate",
    "AssetClusterCreate",
    "AssetClusterUpdate",
    "AssetClusterAssetResponse",
    "AssetClusterResponse",
]
