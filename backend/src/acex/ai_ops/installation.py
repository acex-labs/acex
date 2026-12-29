"""The installation prompt: what the administrators tell every AI about the installation, kept in the database."""

from contextlib import contextmanager

from acex.models.ai_agent import AIInstallationPrompt
from acex.models.authorship import dump_with_audit
from acex_devkit.models.ai_installation import AIInstallationPromptResponse, AIInstallationPromptUpdate


class InstallationPrompt:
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
            row = session.get(AIInstallationPrompt, self.ID)
            return row.text if row else ""

    def get(self) -> AIInstallationPromptResponse:
        with self.session() as session:
            row = session.get(AIInstallationPrompt, self.ID)
            return AIInstallationPromptResponse.model_validate(dump_with_audit(row) if row else {})

    def set(self, payload: AIInstallationPromptUpdate) -> AIInstallationPromptResponse:
        with self.session() as session:
            row = session.get(AIInstallationPrompt, self.ID) or AIInstallationPrompt(id=self.ID)
            row.text = payload.text
            session.add(row)
            session.commit()
            session.refresh(row)
            return AIInstallationPromptResponse.model_validate(dump_with_audit(row))


__all__ = ["InstallationPrompt"]
