"""Keeps an asset's OS version at the one its node reports in its facts."""

import logging

from acex.models.asset import Asset
from acex.models.node import Node
from acex_devkit.models.node_response import AssetRefType
from acex_devkit.models.os_version import OsVersionScheme
from acex_devkit.models.policy import SoftwarePolicyCreate
from acex_devkit.models.state import DeviceFacts

log = logging.getLogger(__name__)


class AssetVersionFromFacts:
    def __init__(self, db_manager):
        self.db = db_manager

    def apply(self, node_id: int, facts: DeviceFacts) -> None:
        """Set the node's asset to the version the node reports, only when that is another version."""
        reported = (facts.os_version or "").strip()
        if not reported:
            return
        session = next(self.db.get_session())
        try:
            node = session.get(Node, node_id)
            if node is None or node.asset_ref_type != AssetRefType.asset:
                return
            asset = session.get(Asset, node.asset_ref_id)
            if asset is None:
                return
            if not OsVersionScheme.for_os(asset.os).accepts(reported):
                log.warning(
                    "Node %s reports version %r, not a %s version; asset %s is left as it is",
                    node_id,
                    reported,
                    asset.os,
                    asset.id,
                )
                return
            key = SoftwarePolicyCreate.version_key
            if asset.os_version is not None and key(asset.os, asset.os_version) == key(asset.os, reported):
                return
            log.info(
                "Asset %s os_version %s -> %s (reported by node %s)", asset.id, asset.os_version, reported, node_id
            )
            asset.os_version = reported
            session.commit()
        finally:
            session.close()
