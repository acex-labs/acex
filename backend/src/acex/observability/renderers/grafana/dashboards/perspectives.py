"""Dashboards across the levels, each for one kind of analysis: changes and compliance over time, and whether the
telemetry itself arrives."""

from acex.observability.renderers.grafana.builder import bargauge_panel, sql_target, stat_panel, table_panel
from acex.observability.renderers.grafana.dashboards.base import Board, Column, Panels, Variable
from acex.observability.renderers.grafana.dashboards.levels import LevelDashboard
from acex.observability.renderers.grafana.dashboards.signals import Collected, Signals


class ChangesComplianceDashboard(LevelDashboard):
    uid = "acex-changes-compliance"
    title = "Changes and compliance"
    description = (
        "How compliant the network is and is becoming, which versions it runs, and how much of its configuration "
        "changes outside the intent flow, and where."
    )
    #: InfluxDB 3 Core reads at most 432 files a query: a week of what is written every hour, or three days of what
    #: is written every minute.
    time_from = "now-7d"
    annotate = False

    def variables(self, collected: Collected) -> list[Variable]:
        return [*self.places(collected), Variable("site", "Site")]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        q = panels.q
        key = "region" if "region" in collected.labels else "site"
        self.governance(board, panels)
        board.row(
            4,
            panels.stat(
                "Nodes changed in shadow",
                q.nodes_with_events(Signals.CHANGE, "Nodes", source="shadow"),
                thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}],
                description="Nodes whose configuration changed outside the intent flow in the range.",
            ),
            self.software_states(panels),
        )
        board.section("Compliance")
        board.row(
            8,
            panels.compliance_over_time(f"Configuration compliance per {key}", "configuration", [key]),
            panels.compliance_over_time(f"Software compliance per {key}", "software", [key]),
        )
        board.row(
            10,
            self.versions(panels),
            panels.lines(
                "Nodes per version",
                [q.versions_over_time()],
                "short",
                [],
                by=["version"],
                description="How an upgrade rolls out: the nodes on each version over time.",
            ),
        )
        board.section("Changes")
        board.row(
            8,
            panels.changes_over_time("Changes over time", description="Per source, stacked."),
            panels.changes_by_source(f"Changes per {key}", key),
        )
        board.row(
            10,
            self.most_shadow(panels, "site", "Sites with most shadow changes"),
            self.most_shadow(panels, "node", "Nodes with most shadow changes"),
        )
        board.row(12, self.recent_changes(panels, "Latest changes"))

    @staticmethod
    def software_states(panels: Panels):
        """The assets in each state of software compliance now."""
        q = panels.q
        states = [
            (Signals.SOFTWARE_GOLDEN, "Golden", "green"),
            (Signals.SOFTWARE_ACCEPTED, "Accepted", "blue"),
            (Signals.SOFTWARE_NOT_ALLOWED, "Not allowed", "red"),
            (Signals.SOFTWARE_NO_POLICY, "No policy", "purple"),
            (Signals.SOFTWARE_UNKNOWN_VERSION, "Unknown version", "text"),
        ]
        targets = [
            sql_target(q.total(signal, [], name, q.COMPLIANCE), ref_id=f"Q{i}", result_format="table")
            for i, (signal, name, _color) in enumerate(states)
        ]
        panel = stat_panel(0, "Software by state", targets, {}, description="Assets per state of software compliance.")
        panel["options"]["colorMode"] = "value"
        panel["options"]["graphMode"] = "none"
        panel["fieldConfig"]["overrides"] = [
            {
                "matcher": {"id": "byName", "options": name},
                "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
            }
            for _signal, name, color in states
        ]
        return panel

    @staticmethod
    def versions(panels: Panels):
        """The nodes on each version of each hardware model now."""
        return table_panel(
            0,
            "Versions per model",
            [sql_target(panels.q.versions(), result_format="table")],
            {},
            description="The nodes on each version of each hardware model.",
            sort_by="Nodes",
        )

    @staticmethod
    def most_shadow(panels: Panels, key: str, title: str):
        query = panels.q.events(Signals.CHANGE, [key], "Shadow", source="shadow")
        panel = bargauge_panel(
            0,
            title,
            [sql_target(query, result_format="table")],
            {},
            unit="short",
            thresholds=[{"color": "orange", "value": None}],
            description="Changes outside the intent flow in the range.",
        )
        # A bar per row of the table, named by its key: the ten with most.
        panel["transformations"] = [
            {"id": "sortBy", "options": {"sort": [{"field": "Shadow", "desc": True}]}},
            {"id": "limit", "options": {"limitField": 10}},
        ]
        return panel


class CollectionDashboard(LevelDashboard):
    uid = "acex-collection"
    title = "Telemetry collection"
    description = "Does the telemetry arrive? What each telemetry agent collects, and the nodes that went silent."
    annotate = False

    def variables(self, collected: Collected) -> list[Variable]:
        return [Variable("telemetry_agent", "Agent")]

    def build(self, board: Board, panels: Panels, collected: Collected) -> None:
        q, by = panels.q, ["telemetry_agent"]
        sources = [(Signals.LOSS, "Ping"), (Signals.UPTIME, "SNMP"), (Signals.INTERFACES_DOWN, "Health")]
        columns = []
        for signal, name in sources:
            columns += [
                Column(f"{name} now", q.nodes(signal, by, f"{name} now"), (signal,)),
                Column(f"{name} (24 h)", q.nodes(signal, by, f"{name} (24 h)", window="1 day"), (signal,)),
            ]
        board.section("Agents")
        board.row(
            8,
            panels.table(
                "Nodes per agent",
                "telemetry_agent",
                columns,
                description="The nodes each agent sent values of in the last five minutes, beside the last day. "
                "Fewer now than in a day means nodes went silent.",
            ),
        )
        board.row(
            8,
            *[
                panels.lines(
                    f"{name} samples",
                    [q.samples(signal, by)],
                    "short",
                    [signal],
                    by=by,
                    description="Values received per agent and interval.",
                )
                for signal, name in sources[:2]
            ],
        )
        board.section("Nodes")
        board.row(12, self.last_seen(panels))

    @staticmethod
    def last_seen(panels: Panels):
        """Each node's last value in a day, the oldest first: the nodes at the top went silent."""
        signal = next((s for s in (Signals.UPTIME, Signals.LOSS) if s.present(panels.collected)), None)
        if signal is None:
            return None
        query = panels.q.last_seen(signal, ["node", "site", "telemetry_agent"])
        panel = table_panel(
            0,
            "Last value per node",
            [sql_target(query, result_format="table")],
            {},
            description="When each node last sent a value, per agent. The oldest are at the top.",
        )
        panel["options"]["sortBy"] = [{"displayName": "Last value", "desc": False}]
        return panel


PERSPECTIVES = [ChangesComplianceDashboard(), CollectionDashboard()]
