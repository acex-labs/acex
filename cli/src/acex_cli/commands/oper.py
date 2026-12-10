"""Operational state: what the drivers last read from each node, one snapshot per node and kind."""

from typing import Annotated

import typer
from acex_devkit.models.oper import OperKind, OperKindInfo

from acex_cli.output import display_list
from acex_cli.sdk import get_sdk

app = typer.Typer(help="Operational state the drivers collect from nodes")


class OperView:
    @staticmethod
    def rows(snapshots: list) -> list[dict]:
        """A row per snapshot, or per entry of a snapshot that is a list, such as neighbours. Nested values, such
        as an interface's identity, are left out of the table."""
        rows = []
        for snapshot in snapshots:
            head = {"node_id": snapshot.node_id, "node": snapshot.node, "collected_at": snapshot.collected_at}
            entries = snapshot.data if isinstance(snapshot.data, list) else [snapshot.data]
            for entry in entries:
                data = entry.model_dump(mode="json")
                rows.append({**head, **{name: value for name, value in data.items() if not isinstance(value, dict)}})
        return rows


@app.command("kinds")
def kinds_cmd(
    ctx: typer.Context,
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """List the kinds of operational state."""
    sdk = get_sdk(ctx.obj.get_active_context())
    display_list(sdk.oper.kinds(), format=format, no_header=no_header, model=OperKindInfo, title="Kinds")


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    kind: Annotated[OperKind, typer.Argument(help="Kind of state")],
    node_id: Annotated[list[int] | None, typer.Option("--node-id", help="Node id (repeatable)")] = None,
    site: str | None = typer.Option(None, "--site", help="The whole site name"),
    region: str | None = typer.Option(None, "--region", help="Region name"),
    availability_zone: str | None = typer.Option(None, "--availability-zone", help="Availability zone name"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated columns"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """Show the latest snapshots of one kind, e.g. `acex oper show lldp_neighbors --site HQ`."""
    sdk = get_sdk(ctx.obj.get_active_context())
    snapshots = sdk.oper.list(kind, node_id=node_id, site=site, region=region, availability_zone=availability_zone)
    rows = OperView.rows(snapshots)
    display_list(
        rows,
        format=format,
        columns=columns.split(",") if columns else list(dict.fromkeys(name for row in rows for name in row)),
        no_header=no_header,
        title=f"{kind.value} state",
    )
