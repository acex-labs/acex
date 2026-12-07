from typing import Annotated, Any, Literal

from acex.settings.section import Section
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import NoDecode


class DatabaseAuditSettings(Section, name="audit.database"):
    """Keep the calls in the ACEX database, in the table of the audit log."""

    enabled: bool = False
    retention_days: int = Field(default=90, ge=1)


class LogAuditSettings(Section, name="audit.log"):
    """Write each call as one JSON line to the log `acex.audit.requests`."""

    enabled: bool = False


class AuditSettings(Section, name="audit"):
    changes: bool = False
    reads: bool = False
    clicks: bool = False
    collapse_seconds: int = Field(default=300, ge=0)
    user_id: Literal["pseudonym", "name", "none"] = "pseudonym"
    pseudonym_key: SecretStr | None = None
    exclude_clients: Annotated[list[str], NoDecode] = []

    database: DatabaseAuditSettings = Field(default_factory=DatabaseAuditSettings)
    log: LogAuditSettings = Field(default_factory=LogAuditSettings)

    @field_validator("exclude_clients", mode="before")
    @classmethod
    def _split(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value
