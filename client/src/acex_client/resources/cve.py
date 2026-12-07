"""CVE client resources — interact with CVE-related endpoints."""

from __future__ import annotations

from acex_devkit.models.cve import (
    CveApiKeyUpdate,
    CveCreate,
    CveEventResponse,
    CveListItem,
    CveResponse,
    CveStateUpdate,
    CveSyncData,
    CveTarget,
    CveTargetCreate,
    CveTargetSynced,
)
from acex_devkit.models.job import JobResponse

from acex_client.http import RestClient
from acex_client.resources.base import ActionMixin, ListMixin, Resource, action


class CveApiKey(Resource, ActionMixin):
    """The backend's singleton NVD API key — `/cves/api_key`."""

    path = "/cves/api_key"

    @action("GET", "")
    def get(self) -> str | None:
        """Get the backend's NVD API key, or None if none is configured."""

    @action("PUT", "")
    def update(self, payload: CveApiKeyUpdate) -> None:
        """Store or replace the backend's encrypted NVD API key."""

    @action("DELETE", "")
    def delete(self) -> None:
        """Remove the backend's NVD API key."""


class Cves(Resource, ListMixin, ActionMixin):
    """CVE resources — `/cves`."""

    path = "/cves"
    list_model = CveListItem

    def __init__(self, rest: RestClient):
        super().__init__(rest)
        self.api_key = CveApiKey(rest)

    @action("POST", "sync")
    def sync(self, payload: CveSyncData) -> JobResponse:
        """Bring the CVEs up to date with NVD, or get the sync already under way. Without targets it syncs every
        CPE product the inventory runs."""

    @action("POST", "targets")
    def add_target(self, payload: CveTargetCreate) -> CveTarget:
        """Fetch the CVEs of a product besides those the inventory runs."""

    @action("DELETE", "targets")
    def remove_target(self, cpe: str) -> None:
        """Stop fetching the CVEs of a product a person added."""

    @action("PUT", "targets/synced")
    def target_synced(self, payload: CveTargetSynced) -> None:
        """Report a product's CVEs brought up to date with NVD."""

    @action("GET", "targets")
    def targets(self) -> list[CveTarget]:
        """The CPE products CVEs are fetched for, the inventory's and those people added, each with when it was last
        synced."""

    @action("GET", "{cve_id}")
    def get(self, cve_id: int) -> CveResponse:
        """A CVE in full, with the assets whose platform it names."""

    @action("POST", "bulk")
    def bulk_create(self, payload: list[CveCreate]) -> list[CveListItem]:
        """Create or refresh CVEs in one request."""

    @action("PUT", "{cve_id}/state")
    def set_state(self, cve_id: int, payload: CveStateUpdate) -> CveResponse:
        """Set what was decided about a CVE."""

    @action("GET", "{cve_id}/events")
    def events(self, cve_id: int) -> list[CveEventResponse]:
        """A CVE's history, the latest first."""
