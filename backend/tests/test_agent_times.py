"""The times of an agent's polls and acknowledgements are sent as UTC with a Z, also for rows stored without one."""

from datetime import UTC, datetime, timedelta

import acex.inventory.inventory  # noqa: F401  — registers all SQLModel tables
import pytest
from acex.inventory.collection_agent_manager import CollectionAgentManager
from acex.models.collection_agent import CollectionAgent
from acex.observability.agents.manager import TelemetryAgentManager
from acex.observability.agents.models import TelemetryAgent
from acex.utils.agent_times import now_text, with_zone
from acex_devkit.models.collection_agent import CollectionAgentAck
from acex_devkit.models.telemetry_agent import TelemetryAgentAck
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

OLD = "2026-11-01T08:15:30.123456"


class _Db:
    def __init__(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)

    def get_session(self):
        with Session(self.engine) as session:
            yield session


@pytest.fixture
def db():
    return _Db()


def _add(db, row) -> int:
    with Session(db.engine) as session:
        session.add(row)
        session.commit()
        return row.id


def _is_now_with_z(value: str) -> bool:
    return value.endswith("Z") and abs(datetime.now(UTC) - datetime.fromisoformat(value)) < timedelta(seconds=30)


@pytest.mark.parametrize(
    ("stored", "sent"),
    [
        (None, None),
        (OLD, f"{OLD}Z"),
        ("2026-11-01T08:15:30", "2026-11-01T08:15:30Z"),
        (f"{OLD}Z", f"{OLD}Z"),
        (f"{OLD}+00:00", f"{OLD}+00:00"),
    ],
)
def test_a_stored_time_is_sent_with_a_zone(stored, sent):
    assert with_zone(stored) == sent


def test_now_is_written_as_utc_with_a_z():
    assert _is_now_with_z(now_text())


def test_a_collection_agent_row_without_a_zone_is_sent_with_one(db):
    agent_id = _add(db, CollectionAgent(name="old", acked_at=OLD, last_manifest_poll=OLD))
    manager = CollectionAgentManager(db)

    for agent in (manager.get(agent_id), manager.query()[0]):
        assert (agent.acked_at, agent.last_manifest_poll) == (f"{OLD}Z", f"{OLD}Z")


def test_a_collection_agent_that_acknowledges_and_polls_gets_times_with_a_z(db):
    agent_id = _add(db, CollectionAgent(name="agent"))
    manager = CollectionAgentManager(db)

    ack = manager.ack_manifest(agent_id, CollectionAgentAck(config_revision=0))
    manager.get_manifest(agent_id)
    agent = manager.get(agent_id)

    assert _is_now_with_z(ack.acked_at)
    assert agent.acked_at == ack.acked_at
    assert _is_now_with_z(agent.last_manifest_poll)


def test_a_telemetry_agent_row_without_a_zone_is_sent_with_one(db):
    agent_id = _add(db, TelemetryAgent(name="old", acked_at=OLD, last_config_poll=OLD))
    agent = TelemetryAgentManager(db).get(agent_id)

    assert (agent.acked_at, agent.last_config_poll) == (f"{OLD}Z", f"{OLD}Z")


def test_a_telemetry_agent_that_acknowledges_and_polls_gets_times_with_a_z(db):
    agent_id = _add(db, TelemetryAgent(name="agent"))
    manager = TelemetryAgentManager(db)

    ack = manager.ack(agent_id, TelemetryAgentAck(config_revision=0))
    manager._touch_last_config_poll(agent_id)
    agent = manager.get(agent_id)

    assert _is_now_with_z(ack.acked_at)
    assert agent.acked_at == ack.acked_at
    assert _is_now_with_z(agent.last_config_poll)
