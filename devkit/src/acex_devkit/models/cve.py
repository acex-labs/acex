"""CVEs: what NVD says about a vulnerability, whether the inventory is affected, and how it is being handled.

Three things are kept apart. The NVD data is refreshed on every scan. Applicability is worked out by ACEX against the
inventory, and changes by itself when a device is upgraded or added. The assessment is what people decided, and only
people change it, except that a decision is reopened when it no longer covers what is affected or it has expired. A
decision is flagged when NVD has changed the CVE since it was made.
"""

import re
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
    field_validator,
    model_validator,
)

from acex_devkit.models.base import PersistedResponse
from acex_devkit.models.cpe import Cpe, CpeConfiguration
from acex_devkit.models.pagination import PaginatedResponse


class CveApplicability(StrEnum):
    """Whether the inventory runs what the CVE describes, as ACEX works it out."""

    affected = "affected"  # at least one asset matches a vulnerable configuration
    unknown = "unknown"  # nothing matches for certain: an asset's version is not known, or NVD has not analysed it
    not_applicable = "not_applicable"  # the CVE is for a platform in the inventory, but no asset's version or model


class CveAssessment(StrEnum):
    """What people decided about the CVE. A CVE without one is untriaged."""

    remediate = "remediate"  # to be fixed, the rationale saying how; resolved once nothing is affected any more
    not_applicable = "not_applicable"  # affected on paper but not of concern, e.g. the feature is off or shielded
    exception = "exception"  # no action needed until a date, the rationale saying why it is acceptable


class CveHandling(StrEnum):
    """Where a CVE is in its handling. Every CVE has exactly one, so the counts of a list add up."""

    untriaged = "untriaged"  # nothing decided yet
    updated = "updated"  # decided, but NVD has changed the CVE since: the decision is to be looked at again
    remediate = "remediate"
    not_applicable = "not_applicable"
    exception = "exception"


class CveApiKeyUpdate(BaseModel):
    """Replace the backend's NVD API key."""

    api_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(repr=False)


class CveReference(BaseModel):
    url: str
    tags: list[str] = Field(default_factory=list)


class CveBase(BaseModel):
    """What a scan keeps of an NVD record."""

    cve_id: str
    published: datetime | None = None
    last_modified: datetime | None = None
    #: NVD's analysis status: Received, Awaiting Analysis, Analyzed, Modified, ...
    vuln_status: str | None = None
    description: str | None = None
    cvss_version: str | None = None
    cvss_score: float | None = None
    base_severity: str | None = None
    cvss_vector: str | None = None
    cwes: list[str] = Field(default_factory=list)
    references: list[CveReference] = Field(default_factory=list)
    #: Set when CISA lists the CVE as exploited in the wild (Known Exploited Vulnerabilities).
    kev_added: date | None = None
    kev_due: date | None = None
    kev_action: str | None = None
    #: The vulnerable configurations, which applicability is worked out from.
    configurations: list[CpeConfiguration] = Field(default_factory=list)

    @field_serializer("published", "last_modified", "kev_added", "kev_due")
    def serialize_date(self, value: date | None) -> str | None:
        return value.isoformat() if value is not None else None


class CveCreate(CveBase):
    """NVD data sent for ingestion; database IDs, applicability, state and timestamps are server-managed."""


class CveStateUpdate(BaseModel):
    """The whole state of a CVE as a person sets it; no assessment takes it back to untriaged. Every assessment has a
    rationale: the action planned, or why the CVE does not concern us or needs no action. An exception holds until
    `valid_until`; a decision that the CVE does not apply may, and a remediation does not."""

    assessment: CveAssessment | None = None
    rationale: Annotated[str, StringConstraints(strip_whitespace=True)] | None = None
    valid_until: date | None = None

    @model_validator(mode="after")
    def _consistent(self):
        if self.assessment is not None and not self.rationale:
            raise ValueError("an assessment needs a rationale")
        if self.assessment == CveAssessment.exception and self.valid_until is None:
            raise ValueError("an exception needs a valid_until date")
        if self.valid_until is not None and self.assessment in (None, CveAssessment.remediate):
            raise ValueError("valid_until is set on an exception or a decision that the CVE does not apply")
        return self

    @field_serializer("valid_until")
    def serialize_date(self, value: date | None) -> str | None:
        return value.isoformat() if value is not None else None


class CveStateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    assessment: CveAssessment | None = None
    rationale: str | None = None
    valid_until: date | None = None
    #: Assets affected when the assessment was made. More than this reopens it.
    assessed_assets: int | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


class CveListItem(PersistedResponse):
    """A CVE as a list shows it."""

    cve_id: str
    published: datetime | None = None
    last_modified: datetime | None = None
    vuln_status: str | None = None
    description: str | None = None
    cvss_score: float | None = None
    base_severity: str | None = None
    kev_added: date | None = None
    kev_due: date | None = None
    applicability: CveApplicability
    affected_assets: int = 0
    state: CveStateResponse
    handling: CveHandling = CveHandling.untriaged
    #: To be remediated, and no asset runs what it describes any more.
    resolved: bool = False
    #: Assessed with a valid_until date that has passed. An expired exception is in the backlog.
    expired: bool = False
    #: In the backlog: to be remediated, or an exception that has expired while the CVE applies.
    backlog: bool = False


class CveAffectedAsset(BaseModel):
    """An asset of a node, as the CVE's applicability sees it."""

    asset_id: int
    node_id: int
    hostname: str | None = None
    site: str | None = None
    vendor: str
    os: str
    os_version: str | None = None
    hardware_model: str
    applicability: CveApplicability


class CveResponse(PersistedResponse, CveBase):
    """A CVE in full, with the assets it was matched against."""

    applicability: CveApplicability
    affected_assets: int = 0
    evaluated_at: datetime | None = None
    state: CveStateResponse
    handling: CveHandling = CveHandling.untriaged
    resolved: bool = False
    expired: bool = False
    backlog: bool = False
    #: Every asset whose platform the CVE names, affected or not.
    assets: list[CveAffectedAsset] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime | None = None


class CveList(PaginatedResponse[CveListItem]):
    """A page of CVEs. `total` is of those matching every filter."""

    #: CVEs per applicability among those matching every filter except applicability. Every value is present.
    applicability_counts: dict[CveApplicability, int] = {}
    #: CVEs per handling among those matching every filter except handling. Every value is present.
    handling_counts: dict[CveHandling, int] = {}


class CveEventResponse(BaseModel):
    """Something that happened to a CVE: a decision, from the audit log, or a change ACEX observed in NVD's data or
    in what the CVE affects."""

    id: int
    source: Literal["audit", "observation"]
    at: datetime
    #: A user name, or "system" for what ACEX did by itself.
    actor: str
    #: The audit action ("cve.state.set") or the kind of observation ("nvd", "applicability").
    kind: str
    message: str
    #: The fields it changed, each as [before, after] in text.
    changes: dict[str, list[str | None]] = Field(default_factory=dict)


class CveTarget(BaseModel):
    """A platform product that CVEs are fetched for: one the inventory runs, with what of it the inventory runs, or
    one a person added."""

    cpe: str
    #: "inventory" follows the inventory and cannot be changed; "manual" was added by a person and can be removed.
    source: Literal["inventory", "manual"] = "inventory"
    vendor: str
    #: The OS of the inventory that runs the product; None for one added by a person.
    os: str | None = None
    os_versions: list[str] = Field(default_factory=list)
    hardware_models: list[str] = Field(default_factory=list)
    assets: int = 0
    #: NVD's changes up to this moment are in; None until the product's CVEs have been fetched once.
    last_synced: datetime | None = None
    added_by: str | None = None
    added_at: datetime | None = None


class CveTargetCreate(BaseModel):
    """A CPE product to fetch CVEs for besides those the inventory runs, as an NVD match string of a whole product:
    ``cpe:2.3:o:cisco:ios_xe_sd-wan``, every version of it."""

    cpe: str

    #: A vendor or product of a CPE 2.3 formatted string: no wildcards, punctuation other than . _ - escaped.
    COMPONENT: ClassVar[re.Pattern] = re.compile(r"(?:[a-z0-9._\-]|\\[^a-z0-9\s])+")

    @field_validator("cpe")
    @classmethod
    def _a_product(cls, value: str) -> str:
        """Lower-cased, with the escapes of the CPE 2.3 formatted string kept, as NVD is sent it."""
        fields = Cpe.UNESCAPED_COLON.split(value.strip().casefold())
        if len(fields) != 5 or fields[:2] != ["cpe", "2.3"]:
            raise ValueError("give a whole product, cpe:2.3:<part>:<vendor>:<product>, without a version")
        part, vendor, product = fields[2:]
        if part not in ("o", "h", "a"):
            raise ValueError("the part is o (operating system), h (hardware) or a (application)")
        if not (cls.COMPONENT.fullmatch(vendor) and cls.COMPONENT.fullmatch(product)):
            raise ValueError(
                "name the vendor and the product with letters, digits, '.', '_' and '-', other punctuation escaped "
                "with a backslash, and no wildcards"
            )
        return f"cpe:2.3:{part}:{vendor}:{product}"


class CveTargetSynced(BaseModel):
    """A product's CVEs are fetched with NVD's changes up to `synced_at`: the next sync fetches what changed after."""

    cpe: str
    synced_at: datetime

    @field_serializer("synced_at")
    def serialize_date(self, value: datetime) -> str:
        return value.isoformat()


class CveSyncData(BaseModel):
    """A CVE sync: the CPE products to bring up to date with NVD, every one the inventory runs when none are given.
    A product never synced is fetched whole; after that, what NVD changed since."""

    model_config = ConfigDict(from_attributes=True)

    targets: list[str] | None = None


class CveSyncResult(BaseModel):
    """The products a CVE sync brought up to date, and how many CVE records it fetched."""

    model_config = ConfigDict(from_attributes=True)

    targets: list[str] = Field(default_factory=list)
    fetched: int = 0
