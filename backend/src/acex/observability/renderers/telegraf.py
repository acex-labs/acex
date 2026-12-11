"""
Telegraf TOML rendering driven by TelemetryComponents.

Free functions (`render_agent_section`, `render_inputs`) compose into
`TelemetryAgentManager._render_telegraf_config`, so the per-agent endpoint
and any future global rendering share the same input source.
"""

from collections.abc import Iterable
from typing import Any

from acex.observability.components.base import TelegrafProcessor, TelemetryComponent


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        escaped = value.replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(value, list):
        return "[" + ", ".join(_format_value(v) for v in value) + "]"
    raise TypeError(f"Unsupported telegraf TOML value: {type(value).__name__}")


def _format_key(key: str) -> str:
    """A bare key when TOML takes it as one, else a quoted key (a state's value, `"2"`)."""
    return key if key.replace("_", "").replace("-", "").isalnum() and not key.isdigit() else _format_value(key)


def _render_kv_block(table: str, items: dict[str, Any], indent: str = "  ") -> list[str]:
    lines = [table]
    for key, value in items.items():
        lines.append(f"{indent}{key} = {_format_value(value)}")
    return lines


def _render_input_block(
    plugin: str,
    config: dict[str, Any],
    tags: dict[str, str],
    subtables: list[dict] | None = None,
) -> list[str]:
    lines = _render_kv_block(f"[[inputs.{plugin}]]", config)
    if tags:
        lines.append(f"  [inputs.{plugin}.tags]")
        for k, v in tags.items():
            lines.append(f"    {k} = {_format_value(v)}")
    for sub in subtables or []:
        lines.append("")
        lines.extend(_render_kv_block(f"  [[inputs.{plugin}.{sub['name']}]]", sub["data"], indent="    "))
    lines.append("")
    return lines


def render_agent_section(
    interval: str = "60s",
    flush_interval: str = "10s",
    hostname: str = "",
) -> str:
    return "\n".join(
        [
            "[agent]",
            f'  hostname = "{hostname}"',
            f'  interval = "{interval}"',
            f'  flush_interval = "{flush_interval}"',
            "",
        ]
    )


def render_inputs(components: Iterable[TelemetryComponent]) -> str:
    """Render only the [[inputs.X]] blocks for the given components.

    Components whose `telegraf_input()` returns None are skipped.
    """
    lines: list[str] = []
    for c in components:
        block = c.telegraf_input()
        if block is None:
            continue
        lines.extend(
            _render_input_block(
                plugin=block["plugin"],
                config=block.get("config", {}),
                tags=block.get("tags", {}),
                subtables=block.get("subtables"),
            )
        )
    return "\n".join(lines)


class ProcessorBlocks:
    """The processors of a set of components, each block once: blocks alike are joined, and the nodes they are
    narrowed to are the nodes of all of them."""

    def __init__(self, components: Iterable[TelemetryComponent]):
        self.blocks: dict[tuple, TelegrafProcessor] = {}
        for component in components:
            for block in component.telegraf_processors():
                known = self.blocks.get(block.key)
                if known is None:
                    self.blocks[block.key] = block
                elif known.node_ids is not None:
                    nodes = None if block.node_ids is None else known.node_ids | block.node_ids
                    self.blocks[block.key] = TelegrafProcessor(block.plugin, block.config, nodes)

    def render(self) -> str:
        lines: list[str] = []
        for block in self.blocks.values():
            config = dict(block.config)
            if block.node_ids is not None:
                # Telegraf passes a metric that matches any one key of a tagpass, so the node must be its only key.
                if "tagpass" in config:
                    raise ValueError(f"processors.{block.plugin} is narrowed to nodes and has a tagpass of its own")
                config["tagpass"] = {"node_id": [str(node_id) for node_id in sorted(block.node_ids)]}
            lines += self.table(f"processors.{block.plugin}", config, array=True)
            lines.append("")
        return "\n".join(lines)

    @classmethod
    def table(cls, name: str, items: dict[str, Any], array: bool = False, depth: int = 0) -> list[str]:
        """A TOML table: its plain keys first, then its tables, then its arrays of tables."""
        indent = "  " * depth
        lines = [f"{indent}[[{name}]]" if array else f"{indent}[{name}]"]
        plain = {k: v for k, v in items.items() if not isinstance(v, dict) and not cls._is_tables(v)}
        lines += [f"{indent}  {_format_key(k)} = {_format_value(v)}" for k, v in plain.items()]
        for key, value in items.items():
            if isinstance(value, dict):
                lines += cls.table(f"{name}.{key}", value, depth=depth + 1)
            elif cls._is_tables(value):
                for item in value:
                    lines += cls.table(f"{name}.{key}", item, array=True, depth=depth + 1)
        return lines

    @staticmethod
    def _is_tables(value: Any) -> bool:
        return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def render_processors(components: Iterable[TelemetryComponent]) -> str:
    """Render the [[processors.X]] blocks the given components need, each once."""
    return ProcessorBlocks(components).render()


def render_snmp_trap_input(
    service_address: str = "udp://:162",
    version: str = "2c",
    community: str | None = None,
    sec_name: str | None = None,
    auth_protocol: str | None = None,
    auth_password: str | None = None,
    sec_level: str | None = None,
    priv_protocol: str | None = None,
    priv_password: str | None = None,
) -> str:
    """Render an `[[inputs.snmp_trap]]` block.

    `version` is one of "2c", "3", or "both". Two `[[inputs.snmp_trap]]`
    blocks cannot share a UDP port, so "both" is rendered as a single
    v3 block — gosnmp does not filter by configured version when
    receiving, so v2c traps are still accepted (without community
    validation). v3 authentication fields are only relevant when
    version includes "3".
    """
    if version == "both":
        version = "3"

    cfg: dict[str, Any] = {"service_address": service_address, "version": version}
    if version == "2c":
        if community:
            cfg["community"] = community
    else:
        if sec_name:
            cfg["sec_name"] = sec_name
        if auth_protocol:
            cfg["auth_protocol"] = auth_protocol
        if auth_password:
            cfg["auth_password"] = auth_password
        if sec_level:
            cfg["sec_level"] = sec_level
        if priv_protocol:
            cfg["priv_protocol"] = priv_protocol
        if priv_password:
            cfg["priv_password"] = priv_password

    lines = _render_kv_block("[[inputs.snmp_trap]]", cfg)
    lines.append("")
    return "\n".join(lines)


def render_syslog_input(
    server: str = "udp://:514",
) -> str:
    """Render an `[[inputs.syslog]]` block (RFC5424 over UDP)."""
    lines = _render_kv_block(
        "[[inputs.syslog]]",
        {"server": server, "syslog_standard": "RFC5424"},
    )
    lines.append("")
    return "\n".join(lines)
