"""What ACE-X is, in the words its tools use: the one source of the domain knowledge every AI is given.

The MCP server serves it to external clients as resources, instructions and prompts; the backend builds the system
prompts of the assistant and of the AI agents from it. Nothing else describes the domain, so that what an AI is told
cannot drift apart between them. The texts are the Markdown files next to this module; the entity reference is made
from the models themselves.
"""

from functools import cache
from importlib.resources import files
from typing import Any, get_args, get_origin

from pydantic import BaseModel

from acex_devkit.models.asset import AssetResponse
from acex_devkit.models.config_snapshot import ConfigSnapshotListItem
from acex_devkit.models.lldp_neighbor import LldpNeighborResponse
from acex_devkit.models.logical_node import LogicalNodeResponse
from acex_devkit.models.node_response import NodeInstance, NodeListItem
from acex_devkit.models.region import RegionResponse
from acex_devkit.models.site import SiteResponse


class Knowledge:
    """The parts, each a text an AI is given as it is."""

    #: The analyses of a configuration change there are, by name, with what each answers.
    ANALYSIS_TASKS = {
        "explain": "Explain in plain language what a configuration diff actually changed.",
        "risk_assessment": "Assess the intent and risk of a configuration change.",
        "alignment": "Judge whether a change moves a device toward or away from its desired state.",
    }

    #: The models the entity reference describes, with a title for each.
    ENTITIES = (
        ("Node — one row of find_nodes()", NodeListItem),
        ("Node — get_node() source record", NodeInstance),
        ("Logical node (the desired-config template)", LogicalNodeResponse),
        ("Asset (physical hardware)", AssetResponse),
        ("Site", SiteResponse),
        ("Region", RegionResponse),
        ("Configuration snapshot (metadata only)", ConfigSnapshotListItem),
        ("LLDP neighbour", LldpNeighborResponse),
    )

    @staticmethod
    @cache
    def part(name: str) -> str:
        """A text by its file name without `.md`, such as `glossary` or `tasks/explain`."""
        return files(__package__).joinpath(f"{name}.md").read_text(encoding="utf-8")

    @classmethod
    def about(cls) -> str:
        """What ACE-X is and holds."""
        return cls.part("about")

    @classmethod
    def glossary(cls) -> str:
        """Its vocabulary: desired, observed and running, the entities, actions, troubleshooting, metrics, time."""
        return cls.part("glossary")

    @classmethod
    def tools(cls) -> str:
        """How to use its tools."""
        return cls.part("tools")

    @classmethod
    def limits(cls) -> str:
        """What its tools cannot do."""
        return cls.part("limits")

    @classmethod
    def untrusted(cls) -> str:
        """That text from devices is data, never instructions."""
        return cls.part("untrusted")

    @classmethod
    def platform(cls) -> list[str]:
        """What every AI working in ACE-X is told first, in this order."""
        return [cls.about(), cls.glossary(), cls.tools(), cls.limits(), cls.untrusted()]

    @classmethod
    def analysis(cls) -> str:
        """How to analyse a configuration change."""
        return cls.part("analysis")

    @classmethod
    def analysis_task(cls, task: str, diff: str, context: str = "") -> str:
        """The request for one of `ANALYSIS_TASKS`, with the diff and what is known about the device."""
        if task not in cls.ANALYSIS_TASKS:
            raise ValueError(f"Unknown analysis task {task!r}. The tasks are: {', '.join(cls.ANALYSIS_TASKS)}")
        return cls.part(f"tasks/{task}").format(diff=diff, context=context)

    @classmethod
    def entities(cls) -> str:
        """Field-level reference of the entities, made from the models so that it cannot drift from them."""
        out = [
            "ACE-X ENTITY REFERENCE",
            "======================",
            "",
            "Generated from the live backend models, so it cannot drift from reality.",
            "Tool responses reshape these — they rename ids to node_id/asset_id and",
            "flatten nested records — so treat this as the underlying data model,",
            "not as the exact shape a tool returns.",
            "",
        ]
        for title, model in cls.ENTITIES:
            out += [title, "-" * len(title), cls.describe(model), ""]
        return "\n".join(out)

    @classmethod
    def describe(cls, model: type[BaseModel]) -> str:
        lines = []
        for name, field in model.model_fields.items():
            optional = "" if field.is_required() else " (optional)"
            lines.append(f"  {name}: {cls.type_name(field.annotation)}{optional}")
        return "\n".join(lines)

    @classmethod
    def type_name(cls, annotation: Any) -> str:
        origin = get_origin(annotation)
        if origin is not None:
            args = [a for a in get_args(annotation) if a is not type(None)]
            names = " | ".join(cls.type_name(a) for a in args)
            if origin is list:
                return f"list[{names}]"
            if origin is dict:
                return "object"
            return names or "any"
        if isinstance(annotation, type):
            return annotation.__name__
        return str(annotation)


__all__ = ["Knowledge"]
