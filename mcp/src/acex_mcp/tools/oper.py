"""Operational state: what the drivers last read from each node, such as its facts and its LLDP neighbours.

One snapshot per node and kind, replaced each time the node is collected. Unlike an action, it does not go to the
device; unlike metrics, it has no history.
"""

from typing import Any

from acex_devkit.models.oper import OperKind
from fastmcp import FastMCP

from ..backend import call, client

READ_ONLY: dict[str, Any] = {"readOnlyHint": True, "openWorldHint": False}


class OperTools:
    """The tools. Each is a plain function to FastMCP, which builds its schema from the signature."""

    @staticmethod
    async def get_oper_state(
        kind: OperKind,
        node_id: int | None = None,
        site: str | None = None,
        region: str | None = None,
        availability_zone: str | None = None,
        limit: int = 50,
    ) -> dict:
        """Get the operational state ACE-X last collected from nodes, one snapshot per node.

        Kinds:
          facts           What the device says it is: vendor, OS and version, model, serial number.
          lldp_neighbors  The neighbours it sees over LLDP or CDP, each local port by name and, where the
                          neighbour is in ACE-X, its remote_node_id.

        A snapshot is a reading from the last collection, stamped with `collected_at`: say when it was taken.
        For a reading now, use the action tools; for traffic, latency and other numbers over time, query_metrics.

        Args:
            kind: "facts" or "lldp_neighbors".
            node_id: One node, from find_nodes().
            site: The whole site name.
            region: Region name.
            availability_zone: Availability zone name.
            limit: Maximum snapshots to return.

        Returns `snapshots`, each with node_id, node (its hostname), collected_at and `data`. If `total`
        exceeds `returned`, narrow the filters rather than raising the limit.
        """
        snapshots = await call(
            client().oper.list,
            kind,
            node_id=node_id,
            site=site,
            region=region,
            availability_zone=availability_zone,
            doing=f"reading the {kind} state of nodes",
        )
        answer = {
            "kind": kind,
            "snapshots": [snapshot.model_dump(mode="json", exclude={"kind"}) for snapshot in snapshots[:limit]],
            "total": len(snapshots),
            "returned": min(len(snapshots), limit),
        }
        if not snapshots:
            answer["note"] = f"No {kind} state has been collected for these nodes."
        return answer


def register(mcp: FastMCP) -> None:
    mcp.tool(OperTools.get_oper_state, annotations=READ_ONLY)
