"""`navigate_to`: the web UI's assistant suggests a page to open. A web-UI affordance, so it lives here and not in
acex_ai, and only the chat is offered it."""

from dataclasses import dataclass

from acex_ai.tools import LocalTool
from acex_ai.types import ToolCall, ToolSpec

#: Suggests a page to the user. Calling it does not navigate anything
#: server-side — the loop intercepts the call and signals the suggestion to
#: the frontend. Deliberately conservative: only off a clear, direct request.
NAVIGATE_TOOL = ToolSpec(
    name="navigate_to",
    description=(
        "Suggest opening another page in the web UI for the user. This does NOT "
        "navigate anything by itself — it shows the user a clickable link; they "
        "decide whether to follow it. Only call this when the user has directly "
        "asked to go to / open / see a specific, known page or entity. If it's not "
        "a clear, direct request, do not call this tool — instead ask in your reply "
        "whether they'd like you to open it, and wait for their confirmation."
    ),
    parameters={
        "type": "object",
        "properties": {
            "page": {
                "type": "string",
                "enum": ["node_detail", "site_detail", "nodes_list", "sites_list", "dashboard"],
                "description": "Which known page to open.",
            },
            "id": {
                "type": "string",
                "description": (
                    "Entity id, for node_detail/site_detail — only if you actually have "
                    "the id itself (e.g. from a tool result). Prefer `name` otherwise."
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "Entity name, for node_detail/site_detail — use this instead of `id` "
                    "whenever you only know it by name (site name, node hostname), which is "
                    "the common case. The UI looks up the id itself. Give the exact name as "
                    "shown, not a guess."
                ),
            },
            "view": {
                "type": "string",
                "enum": [
                    "overview",
                    "desired_config",
                    "observed_config",
                    "config_drift",
                    "config_history",
                    "hardware",
                    "lldp",
                ],
                "description": (
                    "Optional part of node_detail to open: desired_config (what ACE-X intends), "
                    "observed_config (the latest snapshot from the device), config_drift (desired "
                    "against observed), config_history (snapshots over time), hardware, lldp "
                    "(neighbours) or overview."
                ),
            },
            "label": {
                "type": "string",
                "description": "Short link text for the button, e.g. 'Open node SW-CORE-1'.",
            },
        },
        "required": ["page", "label"],
    },
)


@dataclass(slots=True)
class NavigateEvent:
    """A page the assistant suggests opening.

    The frontend renders it as a link the user must click — navigation is
    never automatic.
    """

    data: dict


class NavigateTool(LocalTool):
    spec = NAVIGATE_TOOL

    async def run(self, call: ToolCall):
        yield NavigateEvent(call.arguments)
        yield self.shown(
            call,
            "A link to this page is already shown to the user in the UI. Don't repeat "
            "the raw page/id/path in your reply — just briefly confirm in one short sentence.",
        )
