import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Annotated

import typer
from acex_client import AcexNotFoundError
from acex_client.exceptions import AcexHTTPError
from acex_devkit.configdiffer.configdiffer import ConfigDiffer
from acex_devkit.models import NodeListItem
from acex_devkit.models.config_snapshot import ConfigOutput
from acex_devkit.models.job import JobState
from acex_devkit.models.operations import PatchApplyResult, PatchChange, PatchOutcome, PatchRenderResult

from acex_cli.diff_formatters import (
    print_diff_compact,
    print_diff_flat,
    print_diff_summary,
    print_diff_tree,
)
from acex_cli.errors import CliError, explain
from acex_cli.output import display_list, display_object
from acex_cli.print_utils import print_commands_box
from acex_cli.sdk import get_sdk
from acex_cli.ssh_session import check_session_id, find_public_key, ssh_command, write_files


def _resolve_node_id(sdk, identifier: str) -> int:
    """The id of the node that `identifier` names, as an id or as a hostname. A hostname is matched as a part of
    the name, so one that is the whole name, ignoring case, is taken before the others."""
    if identifier.isdigit():
        return int(identifier)
    matches = sdk.inventory.node_instances.query(hostname=identifier, limit=50).items
    exact = [node for node in matches if (node.hostname or "").lower() == identifier.lower()]
    found = exact or matches
    if not found:
        typer.echo(f"Node '{identifier}' not found.")
        raise typer.Exit(1)
    if len(found) > 1:
        typer.echo(f"Several nodes match '{identifier}':")
        display_list(found, columns=["id", "hostname", "site", "admin_status", "provision_status"], title="")
        typer.echo("Use the id to say which one.")
        raise typer.Exit(1)
    return found[0].id


def _get_node(sdk, identifier: str):
    try:
        return sdk.inventory.node_instances.get(_resolve_node_id(sdk, identifier))
    except AcexNotFoundError:
        typer.echo(f"Node '{identifier}' not found.")
        raise typer.Exit(1) from None


#: The answers of the API that mean a session cannot be had for this node, and the person can connect without one.
SESSION_REFUSALS = (404, 405, 409, 503)


def _primary_connection(node):
    connections = sorted(node.management_connections, key=lambda connection: not connection.primary)
    return connections[0] if connections else None


def _latest_observed(sdk, node_id: int, output: ConfigOutput):
    try:
        snapshot = sdk.inventory.node_instances.get_latest_observed(node_id, output)
    except AcexNotFoundError:
        snapshot = None
    if snapshot is None:
        typer.echo("No observed config found.")
        raise typer.Exit(1)
    return snapshot.content


def _compile_local(sdk, identifier: str, config_maps_dir: str):
    """Compile config locally from config maps on disk. Returns ComposedConfiguration."""
    import importlib.util
    import os
    import sys

    try:
        from acex.config_map import ConfigMap
        from acex.config_map.context import ConfigMapContext
        from acex.configuration import Configuration
    except ImportError as exc:
        typer.echo("Backend package 'acex' not installed. Run: pip install -e ../backend")
        raise typer.Exit(1) from exc

    if not os.path.isdir(config_maps_dir):
        typer.echo(f"Directory not found: {config_maps_dir}")
        raise typer.Exit(1)

    # Fetch logical node from API (we need its attributes for filter matching)
    logical_node = sdk.inventory.logical_nodes.get(_get_node(sdk, identifier).logical_node_id)

    # Discover config maps from local directory
    config_maps = []
    for root, _, files in os.walk(config_maps_dir):
        for f in files:
            if not f.endswith(".py") or f.startswith("_"):
                continue
            file_path = os.path.join(root, f)
            module_name = f"_local_cm_{os.path.splitext(f)[0]}"
            spec = importlib.util.spec_from_file_location(module_name, file_path)
            if not spec or not spec.loader:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as e:
                typer.echo(f"Warning: failed to load {file_path}: {e}")
                continue
            for name, obj in module.__dict__.items():
                if isinstance(obj, ConfigMap) and not isinstance(obj, type):
                    config_maps.append((name, file_path, obj))

    typer.echo(f"Discovered {len(config_maps)} config maps in {config_maps_dir}")

    # Filter and compile
    configuration = Configuration(logical_node.id)
    context = ConfigMapContext(logical_node, configuration, integrations=None)

    matched = 0
    for name, file_path, cm in config_maps:
        if cm.filters is not None:
            match = False
            for exp in cm.filters.as_alternatives():
                if exp.match(logical_node):
                    match = True
                    break
            if not match:
                continue
        matched += 1
        try:
            cm.compile(context)
        except Exception as e:
            typer.echo(f"Error in {name} ({file_path}): {e}")

    typer.echo(f"Compiled {matched} matching config maps")
    return configuration.as_model()


def _desired_config(sdk, node):
    return sdk.inventory.logical_nodes.configuration(id=node.logical_node_id).configuration


def _diff(sdk, node):
    observed = _latest_observed(sdk, node.id, ConfigOutput.PARSED)
    return ConfigDiffer().diff(desired_config=_desired_config(sdk, node), observed_config=observed)


def _driver(sdk, node):
    """The node's driver as installed on this machine, which is what renders its commands here."""
    driver = sdk.neds.get_driver_instance(node.asset.ned_id)
    if driver is None:
        raise CliError(
            f"The driver {node.asset.ned_id} is not installed on this machine, so its commands cannot be rendered here."
        )
    return driver


#: How long `diff apply` waits for a worker to finish a run, in seconds.
RUN_TIMEOUT = 300
UNFINISHED = {JobState.scheduled, JobState.queued, JobState.running}


def _run_result(sdk, run) -> dict:
    """What the node answered in a run of one node, once a worker has finished it."""
    deadline = time.monotonic() + RUN_TIMEOUT
    while (report := sdk.operations.runs.get(run_id=run.id)).state in UNFINISHED:
        if time.monotonic() > deadline:
            typer.echo(
                f"Run {run.id} has not finished after {RUN_TIMEOUT} seconds. Check that a worker is running: "
                "the run stays in ACEX and is still carried out when one takes it."
            )
            raise typer.Exit(1)
        time.sleep(1)
    response = report.responses[0]
    if response.state != JobState.succeeded:
        typer.echo(f"Run {run.id} did not succeed: {response.error or response.state}")
        raise typer.Exit(1)
    return response.result


def _print_changes(changes: list[PatchChange]) -> None:
    for change in changes:
        attributes = f" ({', '.join(change.attributes)})" if change.attributes else ""
        typer.echo(f"  {change.op} {change.path}{attributes}")


# ── App setup ───────────────────────────────────────────────────

app = typer.Typer(help="Node resource commands")
config_app = typer.Typer(help="Node configuration commands")
config_show_app = typer.Typer(help="Show configuration")
config_diff_app = typer.Typer(help="Configuration diff commands")

app.add_typer(config_app, name="config")
config_app.add_typer(config_show_app, name="show")
config_app.add_typer(config_diff_app, name="diff")


# ── Node list / show ────────────────────────────────────────────


@app.command("list")
def list_cmd(
    ctx: typer.Context,
    # Filters (match backend query params)
    site: str | None = typer.Option(None, help="Filter by site (the whole site name)"),
    hostname: str | None = typer.Option(None, help="Filter by hostname (prefix match)"),
    logical_node_id: int | None = typer.Option(None, help="Filter by logical node ID"),
    asset_ref_id: int | None = typer.Option(None, help="Filter by asset ref ID"),
    admin_status: str | None = typer.Option(None, help="Filter by admin status (planned, active, decommissioned)"),
    provision_status: str | None = typer.Option(
        None,
        help=("Filter by provision status (unprovisioned, adopted, enrolled, provisioning, provisioned, failed)"),
    ),
    # Pagination
    limit: int = typer.Option(100, "--limit", "-l", help="Max items to return"),
    offset: int = typer.Option(0, "--offset", help="Items to skip"),
    # Output
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated columns"),
    no_header: bool = typer.Option(False, "--no-header", help="Hide table header"),
):
    """List node instances with optional filters."""
    sdk = get_sdk(ctx.obj.get_active_context())
    filters = _compact(
        site=site,
        hostname=hostname,
        logical_node_id=logical_node_id,
        asset_ref_id=asset_ref_id,
        admin_status=admin_status,
        provision_status=provision_status,
    )
    result = sdk.inventory.node_instances.query(limit=limit, offset=offset, **filters)
    display_list(
        result,
        format=format,
        columns=columns.split(",")
        if columns
        else ["id", "hostname", "site", "admin_status", "provision_status", "vendor", "os", "ned_id"],
        no_header=no_header,
        model=NodeListItem,
        title="Node Instances",
    )


@app.command("show")
def show_cmd(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json, csv"),
    columns: str | None = typer.Option(None, "--columns", "-c", help="Comma-separated fields"),
):
    """Show details for a node instance (by ID or hostname)."""
    sdk = get_sdk(ctx.obj.get_active_context())
    resolved = _get_node(sdk, node)
    flat = _flatten_node(resolved)

    connection = _primary_connection(resolved)
    if connection:
        flat["mgmt_target_ip"] = connection.target_ip
        flat["mgmt_connection_type"] = connection.connection_type

    display_object(
        flat,
        format=format,
        columns=columns.split(",") if columns else None,
        title=f"Node {node}",
    )


@app.command("connect")
def connect_cmd(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    key: Annotated[
        Path | None,
        typer.Option("--key", "-i", help="The public key to get a certificate for. Default: one in ~/.ssh."),
    ] = None,
    user: Annotated[str | None, typer.Option("--user", "-l", help="The user to log in to the device as.")] = None,
    mode: Annotated[
        str,
        typer.Option(
            "--mode",
            help="auto: through the session proxy when the node has a stored login, else to the device. "
            "tunnel: to the device, which asks for its own login. proxy: through the session proxy.",
        ),
    ] = "auto",
    direct: Annotated[
        bool, typer.Option("--direct", help="Connect straight from this computer, without a session.")
    ] = False,
    show_command: Annotated[
        bool, typer.Option("--show-command", help="Open the session and print the ssh command, instead of running it.")
    ] = False,
):
    """Open an SSH session to a node.

    ACEX signs your key for this one session, through the agent of the node's site. You log in with your security
    key when it is needed. `ssh` then runs through the broker, and the session ends when the certificate does.

    When the node has a stored login and the session proxy is set up, the session ends in the proxy, which logs in to
    the device with that login: you do not type a device password, and the lines you type are recorded by ACEX.
    """
    if mode not in ("auto", "tunnel", "proxy"):
        raise CliError("--mode is one of auto, tunnel and proxy.")
    sdk = get_sdk(ctx.obj.get_active_context())
    found = _get_node(sdk, node)
    connection = _primary_connection(found)

    if connection is None:
        typer.echo(f"No management connection found for node '{node}'.")
        raise typer.Exit(1)

    if connection.connection_type != "ssh":
        typer.echo(f"Unsupported connection type '{connection.connection_type}'. Only SSH is supported.")
        raise typer.Exit(1)

    target_ip = connection.target_ip

    if not target_ip:
        typer.echo("Management connection has no target_ip.")
        raise typer.Exit(1)

    if direct:
        typer.echo(f"Connecting to {target_ip} via SSH...")
        os.execvp("ssh", ["ssh", *(["-l", user] if user else []), "--", target_ip])

    public_key = find_public_key(key)
    typer.echo(f"Asking ACEX for a session to {found.logical_node.hostname}...")
    try:
        session = sdk.inventory.node_instances.open_ssh_session(found.id, public_key.read_text().strip(), mode=mode)
    except AcexHTTPError as error:
        # 409: the node or its site cannot have a session. 503: SSH sessions are not set up. 404 and 405: an API that
        # has no such route. In each the person can still connect from this computer.
        if error.status_code in SESSION_REFUSALS:
            raise CliError(f"{explain(error)} To connect straight from this computer, use --direct.") from error
        raise
    check_session_id(session.session_id)
    until = session.expires_at.astimezone().strftime("%H:%M:%S")
    typer.echo(f"Session {session.session_id} through {session.agent_id}, until {until}.")
    if session.mode == "proxy":
        typer.echo(
            "The session ends in the ACEX session proxy, which logs in to the device with its stored login. "
            "The lines you type are recorded."
        )
        if user:
            typer.echo("--user is not used: the proxy logs in with the stored login.")

    directory = None
    if show_command:
        directory = Path.home() / ".acex" / "sessions" / session.session_id
    files = write_files(session, directory)
    command = ssh_command(session, public_key, files, target_ip, user)
    if show_command:
        typer.echo(shlex.join(command))
        return
    try:
        code = subprocess.run(command, check=False).returncode
    except FileNotFoundError as error:
        raise CliError("ssh is not installed here.") from error
    finally:
        shutil.rmtree(files.directory, ignore_errors=True)
    raise typer.Exit(code)


# ── Config show commands ────────────────────────────────────────


@config_show_app.command("local")
def config_show_local(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    dir: str = typer.Option(..., "--dir", "-d", help="Path to local config_maps directory"),
    render: bool = typer.Option(False, "--render", help="Show rendered device config"),
    path: str | None = typer.Option(None, "--path", "-p", help="Drill into section"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json"),
):
    """Compile config locally from config maps on disk."""
    sdk = get_sdk(ctx.obj.get_active_context())
    composed = _compile_local(sdk, node, dir)

    if render:
        node_instance = _get_node(sdk, node)
        _print_rendered(_driver(sdk, node_instance).render(composed, node_instance).payload)
    else:
        _print_parsed_config(composed.model_dump(), path=path, format=format, title=f"Local config — {node}")


@config_show_app.command("desired")
def config_show_desired(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    render: bool = typer.Option(False, "--render", help="Show rendered device config"),
    path: str | None = typer.Option(None, "--path", "-p", help="Drill into section, e.g. system.ntp, interfaces"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json"),
):
    """Show desired config."""
    sdk = get_sdk(ctx.obj.get_active_context())

    node_instance = _get_node(sdk, node)
    if render:
        _print_rendered(sdk.inventory.node_instances.configuration_desired(id=node_instance.id))
    else:
        config = _desired_config(sdk, node_instance)
        _print_parsed_config(config.model_dump(), path=path, format=format, title=f"Desired config — {node}")


@config_show_app.command("observed")
def config_show_observed(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    render: bool = typer.Option(False, "--render", help="Show rendered device config"),
    path: str | None = typer.Option(None, "--path", "-p", help="Drill into section, e.g. system.ntp, interfaces"),
    format: str = typer.Option("table", "--format", "-f", help="Output format: table, json"),
):
    """Show observed (backup) config."""
    sdk = get_sdk(ctx.obj.get_active_context())
    node_id = _resolve_node_id(sdk, node)
    content = _latest_observed(sdk, node_id, ConfigOutput.RENDERED if render else ConfigOutput.PARSED)

    if render:
        _print_rendered(content)
    else:
        _print_parsed_config(content.model_dump(), path=path, format=format, title=f"Observed config — {node}")


# ── Config diff commands ────────────────────────────────────────


@config_diff_app.command("plan")
def config_diff_plan(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    format: str = typer.Option(
        "tree",
        "--format",
        "-f",
        help="Output format: tree, compact, flat, summary, json, commands",
    ),
    max_depth: int | None = typer.Option(None, "--max-depth", "-d", help="Max depth for tree view"),
    no_values: bool = typer.Option(False, "--no-values", help="Hide values in tree view"),
):
    """Show planned diff between observed and desired config."""
    sdk = get_sdk(ctx.obj.get_active_context())
    node_instance = _get_node(sdk, node)
    diff = _diff(sdk, node_instance)

    if format == "json":
        print(json.dumps(diff.model_dump(mode="python"), indent=4, default=str))
    elif format == "summary":
        print_diff_summary(diff)
    elif format == "tree":
        print_diff_tree(diff, max_depth=max_depth, show_values=not no_values)
    elif format == "compact":
        print_diff_compact(diff)
    elif format == "flat":
        print_diff_flat(diff)
    elif format == "commands":
        print(_driver(sdk, node_instance).render_patch(diff, node_instance).payload)
    else:
        typer.echo(f"Unknown format: {format}")
        typer.echo("Available formats: tree, compact, flat, summary, json, commands")


@config_diff_app.command("apply")
def config_diff_apply(
    ctx: typer.Context,
    node: str = typer.Argument(help="Node ID or hostname"),
    path: Annotated[
        list[str] | None,
        typer.Option("--path", "-p", help="Only this part of the config, e.g. system.ntp. Repeat for more"),
    ] = None,
    prune: bool = typer.Option(
        False, "--prune", help="Also remove what the node holds that its desired config does not declare"
    ),
):
    """Send a node the patch that brings it to its desired config.

    ACEX renders the patch from a live read of the node, and a worker sends it with the node's stored login.
    """
    sdk = get_sdk(ctx.obj.get_active_context())
    node_id = _resolve_node_id(sdk, node)

    plan = sdk.operations.patch.render([node_id], paths=path or [], prune=prune)
    rendered = PatchRenderResult.model_validate(_run_result(sdk, plan))
    if rendered.unrendered:
        typer.echo("The node's driver cannot write these, so the patch leaves them out:")
        _print_changes(rendered.unrendered)
    if not rendered.patch:
        if rendered.unrendered:
            typer.echo("Nothing to send.")
            raise typer.Exit(1)
        typer.echo("Nothing to send: the node already holds what its desired config declares.")
        if not prune:
            typer.echo("What it holds besides that is left in place; --prune removes it.")
        return
    print_commands_box(rendered.patch, node_id)

    if not typer.confirm("Are you sure you want to apply the config above?"):
        raise typer.Exit()

    applied = PatchApplyResult.model_validate(_run_result(sdk, sdk.operations.patch.apply(plan.id, [node_id])))
    if applied.outcome == PatchOutcome.changed:
        typer.echo("Nothing was sent: the node has changed since the patch was rendered. Run the command again.")
        raise typer.Exit(1)
    if applied.output.strip():
        typer.echo(applied.output.strip())
    if applied.outcome == PatchOutcome.residual:
        typer.echo("The patch was sent, but the node still differs:")
        _print_changes(applied.changes)
        raise typer.Exit(1)
    typer.echo("Applied. The node was read again and matches.")


# ── Config display helpers ──────────────────────────────────────


def _print_rendered(text: str):
    """Print rendered device config with syntax highlighting."""
    from rich.console import Console
    from rich.panel import Panel
    from rich.syntax import Syntax

    console = Console()
    syntax = Syntax(text, "cisco", theme="monokai", line_numbers=True, word_wrap=True)
    console.print(Panel(syntax, border_style="dim"))


def _navigate_path(data: dict, path: str):
    """Navigate into a nested dict by dotted path. Returns (value, resolved_path)."""
    parts = path.split(".")
    current = data
    resolved = []
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
            resolved.append(part)
        else:
            available = list(current.keys()) if isinstance(current, dict) else []
            typer.echo(f"Path '{'.'.join(resolved + [part])}' not found.")
            if available:
                typer.echo(f"Available keys: {', '.join(available)}")
            raise typer.Exit(1)
    return current


def _is_attribute_value(data) -> bool:
    """Check if a dict looks like an AttributeValue ({value: ..., metadata: ...})."""
    return isinstance(data, dict) and "value" in data and len(data) <= 3


def _unwrap_av(data):
    """Unwrap an AttributeValue, returning (value, source)."""
    value = data.get("value")
    metadata = data.get("metadata", {})
    source = metadata.get("value_source") if isinstance(metadata, dict) else None
    return value, source


def _count_components(data) -> int:
    """Count meaningful items in a config section."""
    if not isinstance(data, dict):
        return 0 if data is None else 1
    if _is_attribute_value(data):
        return 1
    count = 0
    for v in data.values():
        if isinstance(v, dict):
            if _is_attribute_value(v):
                count += 1
            elif v:
                count += len(v)
        elif isinstance(v, list):
            count += len(v)
        elif v is not None:
            count += 1
    return count


def _print_parsed_config(data: dict, path: str | None, format: str, title: str):
    """Display parsed config with AttributeValue awareness."""
    from rich.console import Console
    from rich.table import Table

    console = Console()

    if format == "json":
        section = _navigate_path(data, path) if path else data
        console.print_json(json.dumps(section, indent=2, default=str))
        return

    if path:
        section = _navigate_path(data, path)
        # Single AttributeValue
        if _is_attribute_value(section):
            value, source = _unwrap_av(section)
            console.print(f"[bold]{path}[/bold] = {value}", highlight=False)
            if source and source != "concrete":
                console.print(f"  [dim]source: {source}[/dim]")
            return
        # Dict of AttributeValues (e.g. system.config)
        if (
            isinstance(section, dict)
            and section
            and all(_is_attribute_value(v) for v in section.values() if isinstance(v, dict) and v)
        ):
            _print_attributes_table(console, section, title=path)
            return
        # Container with named entries (e.g. interfaces, ntp.servers)
        if isinstance(section, dict):
            _print_config_section(console, section, path)
            return
        # Fallback
        console.print_json(json.dumps(section, indent=2, default=str))
        return

    # Default: overview table
    table = Table(title=title, show_header=True)
    table.add_column("Section", style="bold cyan")
    table.add_column("Components", style="white", justify="right")
    table.add_column("Drill into", style="dim")

    for section_name, section_data in data.items():
        count = _count_components(section_data) if isinstance(section_data, dict) else (1 if section_data else 0)
        table.add_row(
            section_name,
            str(count),
            f"--path {section_name}" if count > 0 else "",
        )

    console.print(table)
    console.print(
        "[dim]Use --path <section> to drill in, --format json for full dump, --render for device config[/dim]"
    )


def _print_attributes_table(console, data: dict, title: str = ""):
    """Print a dict where values are AttributeValues as a clean table."""
    from rich.table import Table

    table = Table(title=title, show_header=True, title_style="bold", title_justify="left")
    table.add_column("Attribute", style="cyan")
    table.add_column("Value", style="white")
    table.add_column("Source", style="dim")

    for key, val in data.items():
        if _is_attribute_value(val):
            value, source = _unwrap_av(val)
            table.add_row(key, str(value) if value is not None else "", source or "concrete")
        elif val is None:
            table.add_row(key, "", "")
        else:
            table.add_row(key, str(val), "")

    console.print(table)


def _print_config_section(console, data: dict, path: str):
    """Print a config section, handling containers and nested AttributeValues."""

    # Check if entries are named components (e.g. interfaces, ntp.servers)
    for entry_name, entry_data in data.items():
        if not isinstance(entry_data, dict):
            continue

        # Collect AttributeValue fields from this entry
        attrs = {}
        nested = {}
        for k, v in entry_data.items():
            if _is_attribute_value(v):
                attrs[k] = v
            elif k in ("metadata", "identity_fields"):
                continue
            elif isinstance(v, dict) and v:
                nested[k] = v
            elif v is not None:
                attrs[k] = {"value": v}

        if attrs:
            _print_attributes_table(console, attrs, title=f"{path}.{entry_name}")

        for sub_name, sub_data in nested.items():
            sub_path = f"{path}.{entry_name}.{sub_name}"
            if isinstance(sub_data, dict) and sub_data:
                console.print(f"\n[bold dim]{sub_path}[/bold dim] ({len(sub_data)} entries)")
            else:
                console.print(f"\n[bold dim]{sub_path}[/bold dim]")


# ── Util ────────────────────────────────────────────────────────


def _flatten_node(node) -> dict:
    """Flatten NodeInstance into a single-level dict for display."""
    data = node.model_dump() if hasattr(node, "model_dump") else dict(node)
    asset = data.pop("asset", {}) or {}
    logical_node = data.pop("logical_node", {}) or {}

    flat = {
        "id": data.get("id"),
        "hostname": logical_node.get("hostname"),
        "site": logical_node.get("site"),
        "role": logical_node.get("role"),
        "admin_status": data.get("admin_status"),
        "provision_status": data.get("provision_status"),
        "vendor": asset.get("vendor"),
        "os": asset.get("os"),
        "os_version": asset.get("os_version"),
        "hardware_model": asset.get("hardware_model"),
        "serial_number": asset.get("serial_number"),
        "ned_id": asset.get("ned_id"),
        "logical_node_id": data.get("logical_node_id"),
        "asset_ref_id": data.get("asset_ref_id"),
        "asset_ref_type": data.get("asset_ref_type"),
        "created_at": data.get("created_at"),
        "updated_at": data.get("updated_at"),
    }
    return flat


def _compact(**kwargs):
    return {k: v for k, v in kwargs.items() if v is not None}
