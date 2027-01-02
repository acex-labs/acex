from pydantic import BaseModel, Field, model_validator

from acex_devkit.models.base import AuthoredResponse, PersistedResponse
from acex_devkit.models.contact import ContactResponse

#: Letters, digits, dashes and underscores, starting with a letter or digit: what an agent is called in the name of its
#: queue, so that no id can name another queue.
SSH_SESSION_AGENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$"


class SiteBase(BaseModel):
    name: str = Field(default="")
    display_name: str | None = None
    address: str | None = None
    city: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = None
    #: The agent that reaches the devices of this site for an SSH session: one agent per site (its jumphost), shared
    #: by every node of the site. It names the queue the session job goes to. Empty: no session can be opened.
    ssh_session_agent: str | None = Field(default=None, pattern=SSH_SESSION_AGENT_PATTERN)


class SitePlacementFields(BaseModel):
    """Where a site is placed: directly in a region, in an availability zone, or nowhere. Never in both a region and
    a zone; the zone's region is the site's."""

    #: The name of the region the site is placed in directly.
    region: str | None = None
    #: The name of the availability zone the site is placed in.
    availability_zone: str | None = None

    @model_validator(mode="after")
    def _one_placement(self):
        if self.region is not None and self.availability_zone is not None:
            raise ValueError("a site is placed in a region or in an availability zone, not both")
        return self


class SiteCreate(SitePlacementFields, SiteBase):
    pass


class SiteUpdate(SitePlacementFields):
    """Fields left out stay as they are. Giving `region` or `availability_zone` replaces the site's placement with
    what is given, and null places it nowhere."""

    name: str | None = None
    display_name: str | None = None
    address: str | None = None
    city: str | None = None
    country: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    description: str | None = None
    ssh_session_agent: str | None = Field(default=None, pattern=SSH_SESSION_AGENT_PATTERN)


class SiteResponse(PersistedResponse, SiteBase, AuthoredResponse):
    #: The region the site is in, directly or through its availability zone.
    region: str | None = None
    availability_zone: str | None = None
    contacts: list[ContactResponse] = []
