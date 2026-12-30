"""Where the report of an AI agent's run goes, and the message it goes as.

When a run starts it keeps its destinations: the agent's, each from the least severity the agent gives it, or those a
person chose for the task, whatever the report's severity. When the run ends with a report, a delivery is sent to each
destination whose least severity the report reaches. ACE-X decides where a report goes, never the agent.
"""

import logging
from contextlib import contextmanager

from acex.ai_agents.transcript import Transcript
from acex.models.ai_run import AIRun, AIRunDestination
from acex.models.logical_node import LogicalNode
from acex.models.node import Node
from acex_devkit.models.ai_agent import AIAgentResponse
from acex_devkit.models.ai_run import Report, Severity
from acex_devkit.models.notification import DeliveryResponse, Notification, NotificationFact, NotificationItem
from sqlmodel import col, select

logger = logging.getLogger(__name__)


class ReportDelivery:
    #: How severe each severity is, from none at all.
    RANK = {Severity.ok: 0, Severity.info: 1, Severity.warning: 2, Severity.critical: 3}
    LABELS = {Severity.ok: "OK", Severity.info: "Info", Severity.warning: "Warning", Severity.critical: "Critical"}
    #: The longest a task is quoted in a message.
    TASK_LENGTH = 300
    SOURCE = "ai_run"

    def __init__(self, db, notifications=None, web_url: str | None = None):
        """
        Args:
            notifications: The NotificationManager; without it, reports go nowhere.
            web_url: The web interface's address, for the link back to the task.
        """
        self.db = db
        self.notifications = notifications
        self.web_url = web_url

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def check(self, destination_ids: list[int] | None) -> None:
        """Refuse destinations chosen for a task that do not exist (DestinationInvalid)."""
        if destination_ids and self.notifications is not None:
            self.notifications.check(destination_ids)

    def choose(self, session, run_id: int, agent: AIAgentResponse, destination_ids: list[int] | None) -> None:
        """Keep where the run's report is to go: the agent's destinations, or those chosen for the task."""
        if destination_ids is None:
            chosen = {d.destination_id: d.min_severity for d in agent.destinations}
        else:
            chosen = dict.fromkeys(destination_ids, Severity.ok)
        session.add_all(
            AIRunDestination(run_id=run_id, destination_id=id, min_severity=severity) for id, severity in chosen.items()
        )

    def send(self, run_id: int) -> None:
        """Send the run's report, if it made one, to each of its destinations whose least severity it reaches."""
        if self.notifications is None:
            return
        with self.session() as session:
            run = session.get(AIRun, run_id)
            report = Transcript.report(session, run) if run is not None else None
            if report is None:
                return
            rows = session.exec(select(AIRunDestination).where(AIRunDestination.run_id == run_id)).all()
            ids = [row.destination_id for row in rows if self.reaches(report.severity, row.min_severity)]
            if not ids:
                return
            notification = self.notification(session, run, report)
            sent_by = run.started_by
        try:
            self.notifications.send(self.SOURCE, run_id, notification, ids, sent_by)
        except Exception as exc:  # the run has ended either way; its deliveries say what went wrong
            logger.warning(f"[AI agents] the report of run {run_id} could not be sent: {exc}")

    def deliveries(self, run_id: int) -> list[DeliveryResponse]:
        if self.notifications is None:
            return []
        return self.notifications.deliveries(self.SOURCE, run_id)

    def notification(self, session, run: AIRun, report: Report) -> Notification:
        """The report as a message: its severity and summary, the task, and the findings worst first, with the nodes
        they concern by hostname."""
        findings = sorted(report.findings, key=lambda f: self.RANK[f.severity], reverse=True)
        hostnames = self.hostnames(session, {node for finding in findings for node in finding.nodes})
        count = f"{len(findings)} finding{'s' if len(findings) != 1 else ''}" if findings else "nothing to report"
        task = run.task if len(run.task) <= self.TASK_LENGTH else run.task[: self.TASK_LENGTH - 1] + "…"
        return Notification(
            title=f"{run.agent_name}: {self.LABELS[report.severity]} · {count}",
            severity=report.severity,
            summary=report.summary,
            facts=[
                NotificationFact(label="Task", value=task),
                NotificationFact(label="Assigned by", value=run.started_by),
            ],
            items=[
                NotificationItem(
                    title=finding.title,
                    severity=finding.severity,
                    detail=finding.detail,
                    nodes=[hostnames.get(node, f"node {node}") for node in finding.nodes],
                    action=finding.suggested_action,
                )
                for finding in findings
            ],
            link=f"{self.web_url}/autopilot/tasks/{run.id}" if self.web_url else None,
            link_text="Open the task in ACE-X",
        )

    @classmethod
    def reaches(cls, severity: str, least: str) -> bool:
        return cls.RANK[Severity(severity)] >= cls.RANK[Severity(least)]

    @staticmethod
    def hostnames(session, node_ids: set[int]) -> dict[int, str]:
        if not node_ids:
            return {}
        query = (
            select(Node.id, LogicalNode.hostname)
            .join(LogicalNode, LogicalNode.id == Node.logical_node_id)
            .where(col(Node.id).in_(node_ids))
        )
        return {id: hostname for id, hostname in session.exec(query).all() if hostname}


__all__ = ["ReportDelivery"]
