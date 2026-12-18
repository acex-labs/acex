"""The levels a network is looked at from, each a summary of the level under it: Global → Region → Site → Node →
Interface.

Flags go up, comparisons stay down: above a node, a dashboard counts the nodes in a bad state per place (from the
health each telemetry agent sums up), and never compares interfaces across the network. Interfaces are ranked only on
a node's dashboard. A level the network is not modelled with is skipped: without regions, Global lists the sites.
"""

from acex.observability.renderers.grafana.builder import sql_target, table_panel
from acex.observability.renderers.grafana.dashboards.base import (
    Board,
    Column,
    Compliance,
    GeneratedDashboard,
    Look,
    Panels,
    Variable,
)
from acex.observability.renderers.grafana.dashboards.signals import Collected, Signal, Signals, Sql


class LevelDashboard(GeneratedDashboard):
    """What the levels share: the state now, compliance and changes, a table of the level under, and the changes."""

    #: The latest uptime under a day is a restart within it.
    DAY = 86400
    #: A site with more nodes than this shows its worst nodes rather than a line for each.
    LINES_PER_NODE = 50

    @staticmethod
    def presence(collected: Collected) -> Signal | None:
        """The signal that tells the nodes measured: whatever every measured node has."""
        found = [Signals.LOSS, Signals.UPTIME, Signals.INTERFACES_DOWN, Signals.COMPONENTS_NOT_OK]
        return next((signal for signal in found if signal.present(collected)), None)

    #: The flags a node raises about its interfaces and hardware: any of them is a problem.
    FLAGS = [
        Signals.INTERFACES_DOWN,
        Signals.INTERFACES_DISCARDING,
        Signals.INTERFACES_ERRORING,
        Signals.INTERFACES_HOT,
        Signals.INTERFACES_FLAPPING,
        Signals.COMPONENTS_NOT_OK,
    ]

    def health(self, board: Board, panels: Panels, collected: Collected) -> None:
        q, presence = panels.q, self.presence(collected)
        board.section("Health now")
        board.row(
            4,
            panels.stat(
                "Nodes",
                q.nodes(presence, [], "Nodes"),
                signals=[presence],
                description="Nodes that sent a value in the last five minutes.",
            )
            if presence
            else None,
            panels.stat(
                "Measured",
                q.coverage(presence, [], "Measured"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                description="Nodes of the inventory that telemetry reaches now. The others are blind spots.",
                signals=[presence],
            )
            if presence
            else None,
            panels.stat(
                "Nodes down",
                q.nodes(Signals.LOSS, [], "Down", ">= 100"),
                thresholds=Look.PROBLEMS,
                description="Nodes that answered no ping in the last five minutes.",
                signals=[Signals.LOSS],
            ),
            panels.stat(
                "Hardware faults",
                q.nodes(Signals.COMPONENTS_NOT_OK, [], "Hardware", "> 0"),
                thresholds=Look.PROBLEMS,
                description="Nodes with a fan or power supply in a worse state than ok.",
                signals=[Signals.COMPONENTS_NOT_OK],
            ),
            panels.stat(
                "Restarted (24 h)",
                q.nodes(Signals.UPTIME, [], "Restarted", f"< {self.DAY}"),
                thresholds=Look.PROBLEMS,
                description="Nodes up for less than a day.",
                signals=[Signals.UPTIME],
            ),
            panels.stat(
                "Configuration collected",
                q.fresh([], "Fresh"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                description="Nodes of the inventory whose configuration was collected within a day.",
            ),
        )
        board.row(
            4,
            *[
                panels.stat(
                    title,
                    q.nodes(signal, [], name, "> 0"),
                    thresholds=Look.PROBLEMS,
                    description=description,
                    signals=[signal],
                )
                for signal, title, name, description in [
                    (
                        Signals.INTERFACES_DISCARDING,
                        "Nodes with drops",
                        "Drops",
                        "Nodes with an interface that discards packets now.",
                    ),
                    (
                        Signals.INTERFACES_ERRORING,
                        "Nodes with errors",
                        "Errors",
                        "Nodes with an interface that receives or sends errors now.",
                    ),
                    (
                        Signals.INTERFACES_HOT,
                        "Nodes with full links",
                        "Hot",
                        "Nodes with an interface above 80 % of its speed now.",
                    ),
                    (
                        Signals.INTERFACES_FLAPPING,
                        "Nodes with flapping links",
                        "Flapping",
                        "Nodes with an interface that went down or up lately.",
                    ),
                ]
            ],
            panels.stat(
                "Interfaces down",
                q.total(Signals.INTERFACES_DOWN, [], "Interfaces down"),
                thresholds=Look.PROBLEMS,
                description="Interfaces enabled but not up.",
                signals=[Signals.INTERFACES_DOWN],
            ),
        )

    def governance(self, board: Board, panels: Panels) -> None:
        q = panels.q
        board.section("Compliance, risk and changes")
        board.row(
            4,
            panels.stat(
                "Configuration compliance",
                q.share(*Compliance.CONFIGURATION, [], "Configuration"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                description="Desired configuration items present on the nodes, of all desired.",
            ),
            panels.stat(
                "Software compliance",
                q.share(*Compliance.SOFTWARE, [], "Software"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                description="Assets on a golden or accepted version, of those a policy covers.",
            ),
            panels.stat(
                "Exposed to critical CVEs",
                q.nodes(Signals.CVE_CRITICAL, [], "Critical", "> 0", q.COMPLIANCE),
                thresholds=Look.PROBLEMS,
                description="Nodes affected by a critical CVE that is not resolved.",
            ),
            panels.stat(
                "Untriaged CVE findings",
                q.total(Signals.CVE_UNTRIAGED, [], "Untriaged", q.COMPLIANCE),
                thresholds=Look.NOTABLE,
                description="CVEs affecting a node that nobody has looked at yet, counted per node.",
            ),
            panels.stat("Changes", q.events(Signals.CHANGE, [], "Changes"), description="Changes in the range."),
            panels.stat(
                "Through the intent flow",
                q.mean(Signals.CHANGE_VIA_APPLY, "Via apply", 100),
                unit="percent",
                thresholds=Look.CONTROLLED,
                description="The share of the changes in the range made by applying intent, not on the device.",
            ),
            panels.stat(
                "Shadow changes",
                q.events(Signals.CHANGE, [], "Shadow", source="shadow"),
                thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
                description="Changes not made through the intent flow: commands, or on the device itself.",
            ),
        )

    def direction(self, board: Board, panels: Panels, collected: Collected) -> None:
        """Whether things get better or worse: the KPIs over the last week, problems over the last day."""
        q = panels.q
        flags = [s for s in self.FLAGS if s.present(collected)]
        board.section("Direction")
        board.row(
            5,
            panels.trend(
                "Configuration compliance (7 d)",
                q.share_over_time(*Compliance.CONFIGURATION, [], "Configuration"),
                "7d",
                "percent",
                Look.COMPLIANCE,
            ),
            panels.trend(
                "Software compliance (7 d)",
                q.share_over_time(*Compliance.SOFTWARE, [], "Software"),
                "7d",
                "percent",
                Look.COMPLIANCE,
            ),
            panels.trend(
                "Exposed to critical CVEs (7 d)",
                q.nodes_over_time(Signals.CVE_CRITICAL, [], "> 0", "Critical"),
                "7d",
                thresholds=Look.PROBLEMS,
                better="down",
            ),
            panels.trend(
                "Shadow changes per day (7 d)",
                q.events_over_time(Signals.CHANGE, "Shadow", source="shadow"),
                "7d",
                thresholds=Look.NOTABLE,
                better="down",
            ),
            panels.trend(
                "Nodes with a problem (24 h)",
                q.flagged_over_time(flags, "Problems"),
                "24h",
                thresholds=Look.PROBLEMS,
                better="down",
                description="Nodes with any interface or hardware flag raised, per hour.",
            )
            if flags
            else None,
            panels.trend(
                "Nodes down (24 h)",
                q.nodes_over_time(Signals.LOSS, [], ">= 100", "Down"),
                "24h",
                thresholds=Look.PROBLEMS,
                better="down",
                signals=[Signals.LOSS],
            ),
        )

    def summary(self, panels: Panels, collected: Collected, key: str, link: str | None, title: str):
        """A row per place under: its nodes in each bad state, its compliance and risk, and its changes."""
        q, by, presence = panels.q, [key], self.presence(collected)
        flagged = [
            ("Drops", Signals.INTERFACES_DISCARDING),
            ("Errors", Signals.INTERFACES_ERRORING),
            ("Full", Signals.INTERFACES_HOT),
            ("Flapping", Signals.INTERFACES_FLAPPING),
            ("Hardware", Signals.COMPONENTS_NOT_OK),
        ]
        columns = [
            Column("Nodes", q.nodes(presence, by, "Nodes"), (presence,)) if presence else None,
            Column(
                "Measured",
                q.coverage(presence, by, "Measured"),
                (presence,),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                decimals=0,
            )
            if presence
            else None,
            Column("Down", q.nodes(Signals.LOSS, by, "Down", ">= 100"), (Signals.LOSS,), thresholds=Look.PROBLEMS),
            *[
                Column(name, q.nodes(signal, by, name, "> 0"), (signal,), thresholds=Look.PROBLEMS)
                for name, signal in flagged
            ],
            Column(
                "Interfaces down",
                q.total(Signals.INTERFACES_DOWN, by, "Interfaces down"),
                (Signals.INTERFACES_DOWN,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Restarted",
                q.nodes(Signals.UPTIME, by, "Restarted", f"< {self.DAY}"),
                (Signals.UPTIME,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Configuration",
                q.share(*Compliance.CONFIGURATION, by, "Configuration"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                decimals=1,
            ),
            Column(
                "Software",
                q.share(*Compliance.SOFTWARE, by, "Software"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                decimals=1,
            ),
            Column(
                "Critical CVEs",
                q.nodes(Signals.CVE_CRITICAL, by, "Critical CVEs", "> 0", q.COMPLIANCE),
                thresholds=Look.PROBLEMS,
            ),
            Column("Apply", q.events(Signals.CHANGE, by, "Apply", source="apply")),
            Column("Shadow", q.events(Signals.CHANGE, by, "Shadow", source="shadow"), thresholds=Look.NOTABLE),
        ]
        return panels.table(
            title,
            key,
            [c for c in columns if c],
            link=link,
            sort_by="Down" if Signals.LOSS.present(collected) else None,
            description="The state now, compliance and risk, and the changes in the range. Open a row to look closer.",
        )

    def trends(self, board: Board, panels: Panels, collected: Collected, key: str, noun: str) -> None:
        q = panels.q
        board.row(
            8,
            panels.changes_by_source(
                f"Changes per {noun}",
                key,
                description="Through the intent flow (apply) beside the others (shadow): commands, or on the device.",
            ),
            panels.lines(
                f"Nodes down per {noun}",
                [q.nodes_over_time(Signals.LOSS, [key], ">= 100", "down")],
                "short",
                [Signals.LOSS],
                by=[key],
                description="Nodes that answered no ping, per five minutes.",
            ),
        )
        board.row(
            8,
            panels.compliance_over_time(f"Configuration compliance per {noun}", "configuration", [key]),
            panels.compliance_over_time(f"Software compliance per {noun}", "software", [key]),
        )

    def recent_changes(self, panels: Panels, title: str):
        query = panels.q.rows(Signals.CHANGE, ["node", "site", "source", "actor", "lines_changed", "summary"])
        overrides = [
            {
                "matcher": {"id": "byName", "options": "source"},
                "properties": [
                    {
                        "id": "mappings",
                        "value": [
                            {
                                "type": "value",
                                "options": {
                                    name: {"text": name, "color": color} for name, color in Look.SOURCE_COLORS.items()
                                },
                            }
                        ],
                    },
                    {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                ],
            }
        ]
        return table_panel(
            0,
            title,
            [sql_target(query, result_format="table")],
            {},
            overrides=overrides,
            description="The latest changes of configuration in the range, newest first.",
        )

    @staticmethod
    def link(uid: str, variables: list[str], value_of: str) -> str:
        """A link to another level's dashboard for the value of a cell, keeping the range and the places chosen."""
        kept = "".join(f"&${{{v}:queryparam}}" for v in variables)
        return f"/d/{uid}?var-{value_of}=${{__value.raw}}{kept}&${{__url_time_range}}"


class GlobalDashboard(LevelDashboard):
    uid = "acex-global"
    title = "Network overview"
    description = (
        "Is anything wrong, and where? The state of every region now, compliance, and where configuration changes."
    )
    annotate = False  # changes everywhere would cover the graphs

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        key, noun, link = self.top(collected)
        self.health(board, panels, collected)
        self.governance(board, panels)
        self.direction(board, panels, collected)
        board.section(f"Per {noun}")
        board.row(10, self.summary(panels, collected, key, link, f"Per {noun}"))
        self.trends(board, panels, collected, key, noun)
        board.section("Changes")
        board.row(8, panels.changes_over_time("Changes over time", description="Per source, stacked."))

    def top(self, collected: Collected) -> tuple[str, str, str]:
        """What the network's top level is: its regions, or its sites when it has none."""
        if "region" in collected.labels:
            return "region", "region", self.link("acex-region", [], "region")
        return "site", "site", self.link("acex-site", [], "site")


class RegionDashboard(LevelDashboard):
    uid = "acex-region"
    title = "Region overview"
    description = "Is it the region, or one site of it? The state of each site now, compliance, and changes."

    def offered(self, collected: Collected) -> bool:
        return collected.any and "region" in collected.labels

    def variables(self, collected: Collected) -> list[Variable]:
        return [Variable("region", "Region", multi=False), *self.places(collected)[1:]]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        names = [v.name for v in self.variables(collected)]
        self.health(board, panels, collected)
        self.governance(board, panels)
        if "availability_zone" in collected.labels:
            board.section("Per availability zone")
            board.row(8, self.summary(panels, collected, "availability_zone", None, "Per availability zone"))
        board.section("Per site")
        board.row(12, self.summary(panels, collected, "site", self.link("acex-site", names, "site"), "Per site"))
        self.trends(board, panels, collected, "site", "site")
        board.section("Changes")
        board.row(10, panels.changes_over_time("Changes over time"), self.recent_changes(panels, "Latest changes"))


class SiteDashboard(LevelDashboard):
    uid = "acex-site"
    title = "Site overview"
    description = "Which node, and is it the site or the way to it? Each node of a site now, compliance, and changes."

    def variables(self, collected: Collected) -> list[Variable]:
        return [*self.places(collected), Variable("site", "Site", multi=False)]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        q = panels.q
        names = [v.name for v in self.variables(collected)]
        self.health(board, panels, collected)
        self.governance(board, panels)
        board.section("Nodes")
        board.row(12, self.nodes(panels, collected, names))
        board.row(8, self.blind_spots(panels, collected))
        if "role" in collected.labels:
            board.row(6, self.summary(panels, collected, "role", None, "Per role"))
        board.section("Reachability")
        if collected.largest_site <= self.LINES_PER_NODE:
            board.row(
                8,
                panels.series("Latency", Signals.LATENCY, ["node"]),
                panels.series("Packet loss", Signals.LOSS, ["node"]),
            )
            board.row(
                8,
                panels.timeline(
                    "Reachability",
                    q.series(Signals.LOSS, ["node"]),
                    ["node"],
                    Look.LOSS,
                    [Signals.LOSS],
                    description="Packet loss per node: green is clean, red down.",
                ),
            )
        else:
            board.row(
                10,
                panels.top(
                    "Worst latency",
                    q.series(Signals.LATENCY, ["node"]),
                    ["node"],
                    "ms",
                    [Signals.LATENCY],
                    thresholds=Look.LATENCY,
                ),
                panels.top(
                    "Worst packet loss",
                    q.series(Signals.LOSS, ["node"]),
                    ["node"],
                    "percent",
                    [Signals.LOSS],
                    thresholds=Look.LOSS,
                ),
            )
        board.section("Changes")
        board.row(10, panels.changes_over_time("Changes over time"), self.recent_changes(panels, "Latest changes"))

    @staticmethod
    def blind_spots(panels: Panels, collected: Collected):
        """The nodes of the site's inventory that no telemetry reaches now: what the rest of the dashboard cannot
        tell anything about."""
        presence = LevelDashboard.presence(collected)
        if presence is None:
            return None
        overrides = [
            {
                "matcher": {"id": "byName", "options": "Configuration collected"},
                "properties": [
                    {"id": "unit", "value": "dtdurations"},
                    {"id": "displayName", "value": "Configuration collected (ago)"},
                    {
                        "id": "thresholds",
                        "value": {
                            "mode": "absolute",
                            "steps": [{"color": "green", "value": None}, {"color": "red", "value": Sql.FRESH}],
                        },
                    },
                    {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                ],
            }
        ]
        return table_panel(
            0,
            "Not measured",
            [sql_target(panels.q.blind_spots(presence), result_format="table")],
            {},
            overrides=overrides,
            description="Nodes in the inventory that no telemetry reaches: blind spots. Give them a telemetry agent, "
            "a management address, or a binding for their platform.",
        )

    def nodes(self, panels: Panels, collected: Collected, names: list[str]):
        """A row per node of the site: its state now, its compliance and its changes."""
        q = panels.q
        role = ["role"] if "role" in collected.labels else []
        presence = self.presence(collected)
        # A hidden column only carries each node's role into the table.
        carrier = (
            [Column("Up", q.now(presence, ["node", *role], "Up"), (presence,), hidden=True)]
            if presence and role
            else []
        )
        columns = [
            *carrier,
            Column(
                "Loss", q.now(Signals.LOSS, ["node"], "Loss"), (Signals.LOSS,), unit="percent", thresholds=Look.LOSS
            ),
            Column(
                "Latency",
                q.now(Signals.LATENCY, ["node"], "Latency"),
                (Signals.LATENCY,),
                unit="ms",
                thresholds=Look.LATENCY,
            ),
            Column(
                "Uptime", q.now(Signals.UPTIME, ["node"], "Uptime"), (Signals.UPTIME,), unit="s", thresholds=Look.UPTIME
            ),
            Column("CPU", q.now(Signals.CPU, ["node"], "CPU"), (Signals.CPU,), unit="percent", thresholds=Look.LOAD),
            Column(
                "Interfaces down",
                q.now(Signals.INTERFACES_DOWN, ["node"], "Interfaces down"),
                (Signals.INTERFACES_DOWN,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Discarding",
                q.now(Signals.INTERFACES_DISCARDING, ["node"], "Discarding"),
                (Signals.INTERFACES_DISCARDING,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Erroring",
                q.now(Signals.INTERFACES_ERRORING, ["node"], "Erroring"),
                (Signals.INTERFACES_ERRORING,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Full",
                q.now(Signals.INTERFACES_HOT, ["node"], "Full"),
                (Signals.INTERFACES_HOT,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Flapping",
                q.now(Signals.INTERFACES_FLAPPING, ["node"], "Flapping"),
                (Signals.INTERFACES_FLAPPING,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Hardware",
                q.now(Signals.COMPONENTS_NOT_OK, ["node"], "Hardware"),
                (Signals.COMPONENTS_NOT_OK,),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Configuration",
                q.share(*Compliance.CONFIGURATION, ["node"], "Configuration"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                decimals=1,
            ),
            Column(
                "Software",
                q.share(*Compliance.SOFTWARE, ["node"], "Software"),
                unit="percent",
                thresholds=Look.COMPLIANCE,
                decimals=0,
            ),
            Column(
                "Critical CVEs",
                q.now(Signals.CVE_CRITICAL, ["node"], "Critical CVEs", q.COMPLIANCE),
                thresholds=Look.PROBLEMS,
            ),
            Column(
                "Shadow",
                q.events(Signals.CHANGE, ["node"], "Shadow", source="shadow"),
                thresholds=[{"color": "text", "value": None}, {"color": "orange", "value": 1}],
            ),
        ]
        return panels.table(
            "Nodes",
            "node",
            columns,
            link=self.link("acex-node", names, "node"),
            description="Each node now. Open a node to see its interfaces.",
            extra_key_columns=tuple(role),
        )


class NodeDashboard(LevelDashboard):
    uid = "acex-node"
    title = "Node details"
    description = "What is wrong with this node? Its reachability, health, interfaces, compliance and changes."

    def variables(self, collected: Collected) -> list[Variable]:
        return [*self.places(collected), Variable("site", "Site"), Variable("node", "Node", multi=False)]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        q = panels.q
        names = [v.name for v in self.variables(collected)]
        board.section("Now")
        board.row(
            4,
            panels.stat("Packet loss", q.now(Signals.LOSS, [], "Loss"), "percent", Look.LOSS, signals=[Signals.LOSS]),
            panels.stat(
                "Latency", q.now(Signals.LATENCY, [], "Latency"), "ms", Look.LATENCY, signals=[Signals.LATENCY]
            ),
            panels.stat("Uptime", q.now(Signals.UPTIME, [], "Uptime"), "s", Look.UPTIME, signals=[Signals.UPTIME]),
            panels.stat("CPU", q.now(Signals.CPU, [], "CPU"), "percent", Look.LOAD, signals=[Signals.CPU]),
            panels.stat(
                "Hardware faults",
                q.now(Signals.COMPONENTS_NOT_OK, [], "Hardware"),
                thresholds=Look.PROBLEMS,
                signals=[Signals.COMPONENTS_NOT_OK],
            ),
        )
        board.row(
            4,
            *[
                panels.stat(title, q.now(signal, [], title), thresholds=Look.PROBLEMS, signals=[signal])
                for signal, title in [
                    (Signals.INTERFACES_DOWN, "Interfaces down"),
                    (Signals.INTERFACES_DISCARDING, "Discarding"),
                    (Signals.INTERFACES_ERRORING, "Erroring"),
                    (Signals.INTERFACES_HOT, "Full"),
                    (Signals.INTERFACES_FLAPPING, "Flapping"),
                ]
            ],
        )
        board.row(
            4,
            panels.stat(
                "Configuration compliance",
                q.share(*Compliance.CONFIGURATION, [], "Configuration"),
                "percent",
                Look.COMPLIANCE,
            ),
            panels.stat(
                "Software compliance", q.share(*Compliance.SOFTWARE, [], "Software"), "percent", Look.COMPLIANCE
            ),
            panels.stat(
                "Critical CVEs",
                q.now(Signals.CVE_CRITICAL, [], "Critical", q.COMPLIANCE),
                thresholds=Look.PROBLEMS,
                description="CVEs of critical severity that affect the node and are not resolved.",
            ),
            panels.stat("Changes", q.events(Signals.CHANGE, [], "Changes")),
            panels.stat(
                "Shadow changes",
                q.events(Signals.CHANGE, [], "Shadow", source="shadow"),
                thresholds=Look.NOTABLE,
            ),
        )
        board.section("Reachability")
        board.row(
            8,
            panels.series(
                "Latency per probe",
                Signals.LATENCY,
                ["telemetry_agent"],
                description="As each telemetry agent measures it.",
            ),
            panels.series("Packet loss per probe", Signals.LOSS, ["telemetry_agent"]),
        )
        board.section("System")
        board.row(
            8,
            panels.series("Uptime", Signals.UPTIME, ["node"], description="A drop to zero is a restart."),
            panels.series("CPU", Signals.CPU, ["cpu"]),
            panels.series("Memory used", Signals.MEMORY_USED, ["pool"]),
            panels.series("Memory utilization", Signals.MEMORY_UTILIZATION, ["node"]),
        )
        board.row(
            8,
            panels.series("Fans", Signals.FANS, ["component"]),
            panels.series("Power supplies", Signals.PSUS, ["component"]),
        )
        board.section("Interfaces")
        board.row(14, self.interfaces(panels, names))
        board.row(
            10,
            panels.top(
                "Top 10 — traffic in",
                q.series(Signals.IN_OCTETS, ["interface"]),
                ["interface"],
                "bps",
                [Signals.IN_OCTETS],
            ),
            panels.top(
                "Top 10 — traffic out",
                q.series(Signals.OUT_OCTETS, ["interface"]),
                ["interface"],
                "bps",
                [Signals.OUT_OCTETS],
            ),
            panels.top(
                "Top 10 — errors in",
                q.series(Signals.IN_ERRORS, ["interface"]),
                ["interface"],
                "pps",
                [Signals.IN_ERRORS],
                thresholds=Look.PROBLEMS,
            ),
            panels.top(
                "Top 10 — discards out",
                q.series(Signals.OUT_DISCARDS, ["interface"]),
                ["interface"],
                "pps",
                [Signals.OUT_DISCARDS],
                thresholds=Look.PROBLEMS,
            ),
        )
        board.row(12, panels.series("Oper status", Signals.OPER_STATUS, ["interface"]))
        board.section("Compliance and changes")
        board.row(
            8,
            panels.compliance_over_time("Configuration compliance", "configuration", []),
            panels.compliance_over_time("Software compliance", "software", []),
        )
        board.row(10, self.recent_changes(panels, "Changes"))

    def interfaces(self, panels: Panels, names: list[str]):
        """A row per interface of the node, its state and traffic now."""
        q = panels.q
        by = ["interface"]
        return panels.table(
            "Interfaces",
            "interface",
            [
                Column(
                    "Oper",
                    q.now(Signals.OPER_STATUS, by, "Oper"),
                    (Signals.OPER_STATUS,),
                    mappings=Look.state_mappings(Signals.OPER_STATUS),
                ),
                Column(
                    "Admin",
                    q.now(Signals.ADMIN_STATUS, by, "Admin"),
                    (Signals.ADMIN_STATUS,),
                    mappings=Look.state_mappings(Signals.ADMIN_STATUS),
                ),
                Column("Speed", q.now(Signals.SPEED, by, "Speed"), (Signals.SPEED,), unit="Mbits"),
                Column("In", q.now(Signals.IN_OCTETS, by, "In"), (Signals.IN_OCTETS,), unit="bps"),
                Column("Out", q.now(Signals.OUT_OCTETS, by, "Out"), (Signals.OUT_OCTETS,), unit="bps"),
                Column(
                    "In %",
                    q.utilization_now(Signals.IN_OCTETS, by, "In %"),
                    (Signals.IN_OCTETS,),
                    unit="percent",
                    thresholds=Look.LOAD,
                    decimals=1,
                ),
                Column(
                    "Out %",
                    q.utilization_now(Signals.OUT_OCTETS, by, "Out %"),
                    (Signals.OUT_OCTETS,),
                    unit="percent",
                    thresholds=Look.LOAD,
                    decimals=1,
                ),
                Column(
                    "Errors in",
                    q.now(Signals.IN_ERRORS, by, "Errors in"),
                    (Signals.IN_ERRORS,),
                    unit="pps",
                    thresholds=Look.PROBLEMS,
                ),
                Column(
                    "Errors out",
                    q.now(Signals.OUT_ERRORS, by, "Errors out"),
                    (Signals.OUT_ERRORS,),
                    unit="pps",
                    thresholds=Look.PROBLEMS,
                ),
                Column(
                    "Discards in",
                    q.now(Signals.IN_DISCARDS, by, "Discards in"),
                    (Signals.IN_DISCARDS,),
                    unit="pps",
                    thresholds=Look.PROBLEMS,
                ),
                Column(
                    "Discards out",
                    q.now(Signals.OUT_DISCARDS, by, "Discards out"),
                    (Signals.OUT_DISCARDS,),
                    unit="pps",
                    thresholds=Look.PROBLEMS,
                ),
            ],
            link=self.link("acex-interface", names, "interface"),
            description="Each interface now. Open one for its history.",
        )


class InterfaceDashboard(LevelDashboard):
    uid = "acex-interface"
    title = "Interface details"
    description = "What happens on this link? Traffic, packets, errors, discards and state of one interface."

    def offered(self, collected: Collected) -> bool:
        return collected.has(Signals.IN_OCTETS, Signals.OPER_STATUS)

    def variables(self, collected: Collected) -> list[Variable]:
        return [
            *self.places(collected),
            Variable("site", "Site"),
            Variable("node", "Node", multi=False),
            Variable("interface", "Interface", multi=False),
        ]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        q, by = panels.q, ["interface"]
        board.section("Now")
        board.row(
            4,
            self.state(panels, "Oper status", Signals.OPER_STATUS),
            self.state(panels, "Admin status", Signals.ADMIN_STATUS),
            panels.stat("Speed", q.now(Signals.SPEED, [], "Speed"), "Mbits", signals=[Signals.SPEED]),
            panels.stat(
                "In", q.utilization_now(Signals.IN_OCTETS, [], "In"), "percent", Look.LOAD, signals=[Signals.IN_OCTETS]
            ),
            panels.stat(
                "Out",
                q.utilization_now(Signals.OUT_OCTETS, [], "Out"),
                "percent",
                Look.LOAD,
                signals=[Signals.OUT_OCTETS],
            ),
        )
        board.section("Traffic")
        board.row(
            8,
            panels.lines(
                "Traffic",
                [q.series(Signals.IN_OCTETS, [], "in"), q.series(Signals.OUT_OCTETS, [], "out")],
                "bps",
                [Signals.IN_OCTETS, Signals.OUT_OCTETS],
            ),
            panels.lines(
                "Utilization",
                [q.utilization(Signals.IN_OCTETS, [], "in"), q.utilization(Signals.OUT_OCTETS, [], "out")],
                "percent",
                [Signals.IN_OCTETS, Signals.OUT_OCTETS],
                description="Traffic as a share of the interface's speed.",
            ),
        )
        packets = [
            Signals.IN_UNICAST,
            Signals.OUT_UNICAST,
            Signals.IN_MULTICAST,
            Signals.OUT_MULTICAST,
            Signals.IN_BROADCAST,
            Signals.OUT_BROADCAST,
        ]
        errors = [
            Signals.IN_ERRORS,
            Signals.OUT_ERRORS,
            Signals.FCS_ERRORS,
            Signals.ALIGNMENT_ERRORS,
            Signals.SYMBOL_ERRORS,
            Signals.FRAME_TOO_LONG,
            Signals.LATE_COLLISIONS,
        ]
        discards = [Signals.IN_DISCARDS, Signals.OUT_DISCARDS]
        board.row(
            8,
            self.each(panels, "Packets", packets, "pps"),
            self.each(panels, "Errors", errors, "pps"),
            self.each(panels, "Discards", discards, "pps"),
        )
        board.section("State")
        board.row(
            6,
            panels.series("Oper status", Signals.OPER_STATUS, by),
            panels.series("Admin status", Signals.ADMIN_STATUS, by),
        )

    @staticmethod
    def each(panels: Panels, title: str, signals: list[Signal], unit: str):
        """One line per signal collected."""
        shown = [s for s in signals if s.present(panels.collected)]
        queries = [panels.q.series(s, [], s.field) for s in shown]
        return panels.lines(title, queries, unit, shown) if shown else None

    @staticmethod
    def state(panels: Panels, title: str, signal: Signal):
        panel = panels.stat(title, panels.q.now(signal, [], title), signals=[signal])
        if panel:
            panel["fieldConfig"]["defaults"]["mappings"] = Look.state_mappings(signal)
            panel["fieldConfig"]["defaults"]["color"] = {"mode": "fixed", "fixedColor": "text"}
        return panel


LEVELS = [GlobalDashboard(), RegionDashboard(), SiteDashboard(), NodeDashboard(), InterfaceDashboard()]
