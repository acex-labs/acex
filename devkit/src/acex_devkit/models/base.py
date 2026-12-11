from datetime import datetime

from pydantic import BaseModel, ConfigDict


class PersistedResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int


class AuthoredByResponse(BaseModel):
    """Who created an object and who last changed it, as the user name of their token.

    For an object that keeps its own times (a node). None for an object that existed before this was recorded, and for
    one that an external system keeps.
    """

    created_by: str | None = None
    updated_by: str | None = None


class AuthoredResponse(AuthoredByResponse):
    """Who created an object, who last changed it, and when.

    The last writer, not a history. Only a response has it: no create or update body carries these, they are filled in
    from the user of the request.
    """

    created_at: datetime | None = None
    updated_at: datetime | None = None
