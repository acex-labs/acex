"""A notification written for each kind of destination: an Adaptive Card for Teams, Block Kit for Slack, and plain JSON
for any webhook, signed with HMAC-SHA256 when it has a secret."""

import hashlib
import hmac
import json
import re

from acex_devkit.models.notification import DestinationKind, Notification, NotificationItem


class Messages:
    #: The items a message lists at most; the rest are counted.
    MAX_ITEMS = 10
    #: The longest text Slack takes in one block.
    SLACK_TEXT = 3000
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
            body.append({"type": "TextBlock", "text": n.summary, "wrap": True})
        if n.facts:
            body.append({"type": "FactSet", "facts": [{"title": f.label, "value": f.value} for f in n.facts]})
        for item in n.items[: cls.MAX_ITEMS]:
            body.append(cls.teams_item(item))
        if len(n.items) > cls.MAX_ITEMS:
            body.append({"type": "TextBlock", "text": cls.more(n), "isSubtle": True, "wrap": True})
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.4",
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
            blocks.append({"type": "TextBlock", "text": item.detail, "wrap": True})
        if item.action:
            blocks.append({"type": "TextBlock", "text": f"**Suggested:** {item.action}", "wrap": True})
        return {"type": "Container", "separator": True, "spacing": "Medium", "items": blocks}

    # ── Slack ─────────────────────────────────────────────────────────

    @classmethod
    def slack(cls, n: Notification) -> dict:
        """Block Kit, as a Slack incoming webhook takes it; `text` is what notifications show."""
        mark = cls.SLACK_MARKS.get(n.severity or "", "")
        blocks: list[dict] = [{"type": "header", "text": {"type": "plain_text", "text": n.title[:150], "emoji": True}}]
        if n.summary:
            blocks.append(cls.slack_section(cls.mrkdwn(n.summary)))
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
                lines.append(cls.mrkdwn(item.detail))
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
