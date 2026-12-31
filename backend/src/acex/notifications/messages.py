"""A notification written for each kind of destination: an Adaptive Card for Teams, Block Kit for Slack, and plain JSON
for any webhook, signed with HMAC-SHA256 when it has a secret."""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from itertools import zip_longest

from acex_devkit.models.notification import DestinationKind, Notification, NotificationItem


@dataclass(frozen=True, slots=True)
class Table:
    """A Markdown table: its header and its rows of cells."""

    header: list[str]
    rows: list[list[str]]


class MarkdownTables:
    """Markdown split into its text and its tables, for destinations whose Markdown has no tables (Slack, and Teams'
    text blocks)."""

    ROW = re.compile(r"^\s*\|.*\|\s*$")
    RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")

    @classmethod
    def split(cls, markdown: str) -> list[str | Table]:
        """The text between the tables, and each table, in order; text that is only white space is left out."""
        lines = markdown.splitlines()
        parts: list[str | Table] = []
        text: list[str] = []
        i = 0
        while i < len(lines):
            if cls.ROW.match(lines[i]) and i + 1 < len(lines) and cls.RULE.match(lines[i + 1]):
                end = i + 2
                while end < len(lines) and cls.ROW.match(lines[end]):
                    end += 1
                cls.flush(parts, text)
                parts.append(Table(cls.cells(lines[i]), [cls.cells(line) for line in lines[i + 2 : end]]))
                i = end
                continue
            text.append(lines[i])
            i += 1
        cls.flush(parts, text)
        return parts

    @staticmethod
    def flush(parts: list[str | Table], text: list[str]) -> None:
        joined = "\n".join(text).strip("\n")
        if joined.strip():
            parts.append(joined)
        text.clear()

    @staticmethod
    def cells(line: str) -> list[str]:
        return [cell.strip() for cell in line.strip().strip("|").split("|")]


class Messages:
    #: The items a message lists at most; the rest are counted.
    MAX_ITEMS = 10
    #: The longest text Slack takes in one block, and how many blocks a long text may fill.
    SLACK_TEXT = 3000
    SLACK_SECTIONS = 12
    SEVERITY_LABELS = {"ok": "OK", "info": "Info", "warning": "Warning", "critical": "Critical"}
    #: Adaptive Card text colours.
    TEAMS_COLORS = {"ok": "good", "info": "accent", "warning": "warning", "critical": "attention"}
    SLACK_MARKS = {
        "ok": ":large_green_circle:",
        "info": ":large_blue_circle:",
        "warning": ":large_orange_circle:",
        "critical": ":red_circle:",
    }

    @classmethod
    def body(cls, kind: str, notification: Notification, source_kind: str, source_id: int | None) -> str:
        """The message as a destination of `kind` takes it, serialized."""
        if kind == DestinationKind.teams:
            payload = cls.teams(notification)
        elif kind == DestinationKind.slack:
            payload = cls.slack(notification)
        else:
            payload = cls.webhook(notification, source_kind, source_id)
        return json.dumps(payload, ensure_ascii=False)

    # ── Teams ─────────────────────────────────────────────────────────

    @classmethod
    def teams(cls, n: Notification) -> dict:
        """A message with an Adaptive Card, as a Teams Workflows webhook takes it."""
        body: list[dict] = [
            {
                "type": "TextBlock",
                "text": n.title,
                "size": "Large",
                "weight": "Bolder",
                "wrap": True,
                "color": cls.TEAMS_COLORS.get(n.severity or "", "default"),
            }
        ]
        if n.summary:
            body.extend(cls.teams_text(n.summary))
        if n.facts:
            body.append({"type": "FactSet", "facts": [{"title": f.label, "value": f.value} for f in n.facts]})
        for item in n.items[: cls.MAX_ITEMS]:
            body.append(cls.teams_item(item))
        if len(n.items) > cls.MAX_ITEMS:
            body.append({"type": "TextBlock", "text": cls.more(n), "isSubtle": True, "wrap": True})
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.5",
            "msteams": {"width": "Full"},
            "body": body,
        }
        if n.link:
            card["actions"] = [{"type": "Action.OpenUrl", "title": n.link_text, "url": n.link}]
        attachment = {"contentType": "application/vnd.microsoft.card.adaptive", "contentUrl": None, "content": card}
        return {"type": "message", "attachments": [attachment]}

    @classmethod
    def teams_item(cls, item: NotificationItem) -> dict:
        label = cls.SEVERITY_LABELS.get(item.severity or "", item.severity or "")
        blocks: list[dict] = [
            {
                "type": "TextBlock",
                "text": f"{item.title}{f' · {label}' if label else ''}",
                "weight": "Bolder",
                "wrap": True,
                "color": cls.TEAMS_COLORS.get(item.severity or "", "default"),
            }
        ]
        if item.nodes:
            nodes = ", ".join(item.nodes)
            blocks.append({"type": "TextBlock", "text": nodes, "isSubtle": True, "wrap": True, "spacing": "None"})
        if item.detail:
            blocks.extend(cls.teams_text(item.detail))
        if item.action:
            blocks.append({"type": "TextBlock", "text": f"**Suggested:** {item.action}", "wrap": True})
        return {"type": "Container", "separator": True, "spacing": "Medium", "items": blocks}

    @classmethod
    def teams_text(cls, markdown: str) -> list[dict]:
        """Markdown as text blocks, with each table as an Adaptive Card table."""
        return [
            cls.teams_table(part) if isinstance(part, Table) else {"type": "TextBlock", "text": part, "wrap": True}
            for part in MarkdownTables.split(markdown)
        ]

    @classmethod
    def teams_table(cls, table: Table) -> dict:
        """A table with its header as the first row; a row shorter than the widest is filled with empty cells."""
        width = max(len(row) for row in [table.header, *table.rows])
        rows = [
            {
                "type": "TableRow",
                "cells": [cls.teams_cell(text, header=n == 0) for text in cells + [""] * (width - len(cells))],
            }
            for n, cells in enumerate([table.header, *table.rows])
        ]
        return {
            "type": "Table",
            "columns": [{"width": 1} for _ in range(width)],
            "firstRowAsHeader": True,
            "showGridLines": True,
            "gridStyle": "accent",
            "rows": rows,
        }

    @staticmethod
    def teams_cell(text: str, header: bool) -> dict:
        block = {"type": "TextBlock", "text": text, "wrap": True, **({"weight": "Bolder"} if header else {})}
        return {"type": "TableCell", "items": [block]}

    # ── Slack ─────────────────────────────────────────────────────────

    @classmethod
    def slack(cls, n: Notification) -> dict:
        """Block Kit, as a Slack incoming webhook takes it; `text` is what notifications show."""
        mark = cls.SLACK_MARKS.get(n.severity or "", "")
        blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": n.title[:150], "emoji": True}}]
        if n.summary:
            blocks.extend(cls.slack_sections(cls.slack_text(n.summary)))
        if n.facts:
            fields = [{"type": "mrkdwn", "text": f"*{f.label}*\n{f.value}"[:2000]} for f in n.facts[:10]]
            blocks.append({"type": "section", "fields": fields})
        if n.items:
            blocks.append({"type": "divider"})
        for item in n.items[: cls.MAX_ITEMS]:
            lines = [f"{cls.SLACK_MARKS.get(item.severity or '', '')} *{item.title}*".strip()]
            if item.nodes:
                lines.append(", ".join(f"`{node}`" for node in item.nodes))
            if item.detail:
                lines.append(cls.slack_text(item.detail))
            if item.action:
                lines.append(f"_Suggested:_ {cls.mrkdwn(item.action)}")
            blocks.append(cls.slack_section("\n".join(lines)))
        if len(n.items) > cls.MAX_ITEMS:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": cls.more(n)}]})
        if n.link:
            button = {"type": "button", "text": {"type": "plain_text", "text": n.link_text}, "url": n.link}
            blocks.append({"type": "actions", "elements": [button]})
        return {"text": f"{mark} {n.title}".strip(), "blocks": blocks}

    @classmethod
    def slack_text(cls, markdown: str) -> str:
        """Markdown as Slack writes it, with each row of a table as a line: the first cell in bold, then the others
        named by their column."""
        parts = [
            "\n".join(cls.slack_row(part.header, row) for row in part.rows) if isinstance(part, Table) else part
            for part in MarkdownTables.split(markdown)
        ]
        return cls.mrkdwn("\n\n".join(parts))

    @staticmethod
    def slack_row(header: list[str], cells: list[str]) -> str:
        first, *rest = cells or [""]
        named = [
            f"{name}: {cell}" if name else cell for name, cell in zip_longest(header[1:], rest, fillvalue="") if cell
        ]
        return " · ".join([f"• **{first}**" if first else "•", *named])

    @classmethod
    def slack_sections(cls, text: str) -> list[dict]:
        """A long text as several sections, split between paragraphs, then lines, where it can be; what does not fit
        in SLACK_SECTIONS is cut."""
        chunks: list[str] = []
        rest = text
        while rest and len(chunks) < cls.SLACK_SECTIONS:
            if len(rest) <= cls.SLACK_TEXT:
                chunks.append(rest)
                break
            cut = rest.rfind("\n\n", 0, cls.SLACK_TEXT)
            if cut <= 0:
                cut = rest.rfind("\n", 0, cls.SLACK_TEXT)
            if cut <= 0:
                cut = cls.SLACK_TEXT - 1
            chunks.append(rest[:cut])
            rest = rest[cut:].lstrip("\n")
        else:
            if rest:
                chunks[-1] = chunks[-1][: cls.SLACK_TEXT - 1] + "…"
        return [cls.slack_section(chunk) for chunk in chunks]

    @classmethod
    def slack_section(cls, text: str) -> dict:
        if len(text) > cls.SLACK_TEXT:
            text = text[: cls.SLACK_TEXT - 1] + "…"
        return {"type": "section", "text": {"type": "mrkdwn", "text": text}}

    @staticmethod
    def mrkdwn(markdown: str) -> str:
        """Markdown as Slack writes it: bold as *one star*, headings as bold lines, links as <url|text>."""
        text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", markdown)
        text = re.sub(r"^#{1,6}\s+(.+)$", r"*\1*", text, flags=re.MULTILINE)
        return re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"<\2|\1>", text)

    # ── Any webhook ───────────────────────────────────────────────────

    @staticmethod
    def webhook(n: Notification, source_kind: str, source_id: int | None) -> dict:
        return {"source": {"kind": source_kind, "id": source_id}, "notification": n.model_dump(mode="json")}

    @staticmethod
    def signature(secret: str, body: str) -> str:
        """The X-ACEX-Signature of `body`: `sha256=` and the hex HMAC-SHA256 of the body with the secret."""
        return "sha256=" + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()

    @classmethod
    def more(cls, n: Notification) -> str:
        return f"… and {len(n.items) - cls.MAX_ITEMS} more."


__all__ = ["Messages"]
