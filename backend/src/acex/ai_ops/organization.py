"""The organization context: what the administrators tell every AI about the organization, kept in the database."""

from contextlib import contextmanager

from acex.models.ai_agent import AIOrganizationContext
from acex.models.authorship import dump_with_audit
from acex_devkit.models.ai_organization import AIOrganizationContextResponse, AIOrganizationContextUpdate


class OrganizationContext:
    ID = 1

    def __init__(self, db):
        self.db = db

    @contextmanager
    def session(self):
        session = next(self.db.get_session())
        try:
            yield session
        finally:
            session.close()

    def text(self) -> str:
        """The prompt as it is now; empty while none is written."""
        with self.session() as session:
            row = session.get(AIOrganizationContext, self.ID)
            return row.text if row else ""

    def get(self) -> AIOrganizationContextResponse:
        with self.session() as session:
            row = session.get(AIOrganizationContext, self.ID)
            return AIOrganizationContextResponse.model_validate(dump_with_audit(row) if row else {})

    def set(self, payload: AIOrganizationContextUpdate) -> AIOrganizationContextResponse:
        with self.session() as session:
            row = session.get(AIOrganizationContext, self.ID) or AIOrganizationContext(id=self.ID)
            row.text = payload.text
            session.add(row)
            session.commit()
            session.refresh(row)
            return AIOrganizationContextResponse.model_validate(dump_with_audit(row))


__all__ = ["OrganizationContext"]
