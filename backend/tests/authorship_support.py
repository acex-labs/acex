"""What the tests of who created and changed an object share."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from acex.api import auth
from acex.automation_engine.automationengine import AutomationEngine
from acex.database import Connection
from acex.models.authorship import ACTOR, audit_of
from acex.settings import Settings
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import set_attribute
from sqlmodel import Session


class Clock:
    """The time the listener sees, moved by the test."""

    def __init__(self):
        self.now = datetime(2026, 12, 8, 9, 0, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def later(self, **delta) -> datetime:
        self.now += timedelta(**delta)
        return self.now


@contextmanager
def acting(name: str | None):
    """Run as the user of a request, or as nobody."""
    token = ACTOR.set(name)
    try:
        yield
    finally:
        ACTOR.reset(token)


def add(db, row):
    """Save a row the way the database plugin does, and return its id."""
    with Session(db.connection.engine) as session:
        session.add(row)
        session.commit()
        return row.id


def edit(db, model, id, **values):
    """What `DatabasePlugin.update` does: set every key it was given, even to its value, and save."""
    with Session(db.connection.engine) as session:
        row = session.get(model, id)
        for key, value in values.items():
            setattr(row, key, value)
        session.add(row)
        session.commit()


def stored(db, model, id) -> dict:
    """Who and when, as the database holds it (SQLite gives the times back without their zone)."""
    with Session(db.connection.engine) as session:
        values = audit_of(session.get(model, id))
    return {key: value.replace(tzinfo=UTC) if key.endswith("_at") and value else value for key, value in values.items()}


def given(row, **values):
    """Name an author or a time on a row. The columns are not fields, so a constructor drops them."""
    for key, value in values.items():
        set_attribute(row, key, value)
    return row


@contextmanager
def running_app(tmp_path, monkeypatch):
    """The whole app on a database of its own, as a client that calls as any user: `as_user("alice")`, or as nobody
    with `as_user(None)`. `client.engine` is the automation engine, for reading rows back."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACEX_CREDENTIALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    engine = AutomationEngine(db_connection=Connection(), settings=Settings(dev=True))
    engine.db.create_tables()
    app = engine.create_app()
    claims = {}

    def as_user(name: str | None):
        if name is None:
            app.dependency_overrides.pop(auth.get_current_user, None)
        else:
            claims.update(preferred_username=name)
            app.dependency_overrides[auth.get_current_user] = lambda: claims

    with TestClient(app) as client:
        client.engine = engine
        client.as_user = as_user
        try:
            yield client
        finally:
            auth.set_dev_mode(False)
            auth.configure(None)
