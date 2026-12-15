from typing import Annotated

import typer
from acex_client import AcexNotFoundError
from acex_devkit.models.compliance import ComplianceSummary
from acex_devkit.models.site import SiteResponse

from acex_cli.output import display_list, display_object
from acex_cli.sdk import get_sdk

app = typer.Typer(help="Site commands: which sites there are and how each one is doing")

NODE_COLUMNS = ["id", "hostname", "role", "admin_status", "provision_status", "vendor", "os"]


def _get_site(sdk, identifier: str):
    """The site that `identifier` names, as an id or as a name. A name is matched as a part of the name, so one
    that is the whole name, ignoring case, is taken before the others."""
    if identifier.isdigit():
        try:
            return sdk.inventory.sites.get(int(identifier))
        except AcexNotFoundError:
            typer.echo(f"Site '{identifier}' not found.")
            raise typer.Exit(1) from None
    matches = sdk.inventory.sites.query(name=identifier, limit=50).items
    exact = [site for site in matches if site.name.lower() == identifier.lower()]
    found = exact or matches
    if not found:
        typer.echo(f"Site '{identifier}' not found.")
        raise typer.Exit(1)
    if len(found) > 1:
        typer.echo(f"Several sites match '{identifier}':")
        display_list(found, columns=["id", "name", "region", "city", "country"], title="")
        typer.echo("Use the id to say which one.")
        raise typer.Exit(1)
    return found[0]


def _all_sites(sdk, **filters) -> list:
    sites, offset = [], 0
    while True:
        page = sdk.inventory.sites.query(limit=100, offset=offset, **filters)
        sites += page.items
        offset += len(page.items)
        if not page.items or offset >= page.total:
            return sites


def _percent(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _overview_row(site, summary: ComplianceSummary) -> dict:
    configuration, software = summary.configuration, summary.software
    return {
        "site": site.name,
        "region": site.region,
        "nodes": configuration.nodes_total,
        "not_collected": configuration.nodes_not_collected,
        "config_compliance": _percent(configuration.compliance_percentage),
        "assets": software.assets_total,
        "software_compliance": _percent(software.compliance_percentage),
    }


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    name: str | None = typer.Option(None, help="Filter by name (a part of the name)"),
    region: Annotated[list[str] | None, typer.Option(help="Filter by region (repeat for several)")] = None,
    availability_zone: Annotated[
        list[str] | None, typer.Option(help="Filter by availability zone (repeat for several)")
    ] = None,
    city: Annotated[list[str] | None, typer.Option(help="Filter by city (the whole name, repeat for several)")] = None,
    country: Annotated[
        list[str] | None, typer.Option(help="Filter by country (the whole name, repeat for several)")
    ] = None,
    search: str | None = typer.Option(
        None, "--search", "-s", help="Text found in the name, display name, city, country or address"
    ),
    limit: int = typer.Option(100, "--limit", "-l", help="Max items to return"),
    offset: int = typer.Option(0, "--offset", help="Items to skip"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated columns"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """List sites with optional filters."""
    sdk = get_sdk(ctx.obj.get_active_context())
    result = sdk.inventory.sites.query(
        limit=limit,
        offset=offset,
        name=name,
        region=region,
        availability_zone=availability_zone,
        city=city,
        country=country,
        q=search,
    )
    display_list(
        result,
        format=format,
        columns=columns.split(",")
        if columns
        else ["id", "name", "display_name", "region", "availability_zone", "city", "country"],
        no_header=no_header,
        model=SiteResponse,
        title="Sites",
    )


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    site: str = typer.Argument(help="Site id or name"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated fields"),
):
    """Show a site, and in the table format its contacts and the nodes at it."""
    sdk = get_sdk(ctx.obj.get_active_context())
    found = _get_site(sdk, site)
    table = format == "table"
    display_object(
        found,
        format=format,
        columns=columns.split(",") if columns else None,
        exclude=["contacts"] if table else None,
        title=f"Site {found.name}",
    )
    if not table:
        return
    if found.contacts:
        display_list(found.contacts, title="Contacts")
    nodes = sdk.inventory.node_instances.query(site=found.name, limit=500)
    display_list(nodes, columns=NODE_COLUMNS, title=f"Nodes at {found.name}")


@app.command("overview")
def overview_cmd(
    ctx: typer.Context,
    region: str | None = typer.Option(None, help="Only the sites in this region"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated columns"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """How each site is doing: its nodes, how many have no configuration collected, and the compliance of the
    configuration and of the software, as a percentage. Every site is listed, also one without nodes."""
    sdk = get_sdk(ctx.obj.get_active_context())
    overview = sdk.compliance.region(region_name=region) if region else sdk.compliance.overview()
    sites = sorted(_all_sites(sdk, region=[region] if region else None), key=lambda site: site.name)
    rows = [_overview_row(site, overview.sites.get(site.name, ComplianceSummary())) for site in sites]
    display_list(
        rows,
        format=format,
        columns=columns.split(",") if columns else list(rows[0]) if rows else None,
        no_header=no_header,
        title="Sites",
    )
