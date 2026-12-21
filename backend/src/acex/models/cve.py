from datetime import UTC, date, datetime

from acex_devkit.models.cve import CveApplicability
from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field, Relationship, SQLModel


def utcnow():
    return datetime.now(UTC)


def cve_fk(primary_key: bool = False):
    """The CVE a row belongs to; removed with it."""
    return Field(
        sa_column=Column(
            Integer, ForeignKey("cve.id", ondelete="CASCADE"), primary_key=primary_key, nullable=False, index=True
        )
    )


class Cve(SQLModel, table=True):
    """A CVE as a scan keeps it, with its applicability to the inventory as last worked out.

    `content_hash` changes when NVD changes what the CVE says or which configurations are vulnerable; `matched_hash`
    is the content its rows in `cve_match` were worked out from."""

    __tablename__ = "cve"

    id: int | None = Field(default=None, primary_key=True)
    cve_id: str = Field(unique=True, index=True)
    published: datetime | None = Field(default=None, index=True)
    last_modified: datetime | None = Field(default=None, index=True)
    vuln_status: str | None = None
    description: str | None = None
    cvss_version: str | None = None
    cvss_score: float | None = Field(default=None, index=True)
    base_severity: str | None = None
    cvss_vector: str | None = None
    kev_added: date | None = None
    kev_due: date | None = None
    kev_action: str | None = None
    content_hash: str | None = Field(default=None, index=True)
    matched_hash: str | None = None
    #: A CveApplicability, kept as text so a new value needs no change of a database type.
    applicability: str = Field(default=CveApplicability.unknown.value, index=True)
    affected_assets: int = 0
    evaluated_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow, index=True)
    updated_at: datetime | None = None


class CveCwe(SQLModel, table=True):
    """A weakness (CWE) the CVE is classed as."""

    __tablename__ = "cve_cwe"

    cve_id: int = cve_fk(primary_key=True)
    cwe: str = Field(primary_key=True)


class CveReference(SQLModel, table=True):
    """A link NVD gives for the CVE: an advisory, a patch, an exploit."""

    __tablename__ = "cve_reference"

    id: int | None = Field(default=None, primary_key=True)
    cve_id: int = cve_fk()
    url: str
    #: NVD's tags for the link, comma separated: "Vendor Advisory, Patch".
    tags: str = ""


class CveCpeMatch(SQLModel, table=True):
    """One criterion of a vulnerable configuration, with the node and configuration it is in.

    NVD nests criteria in nodes and nodes in configurations; a row carries the operator and negation of both, and
    their position, so the configurations are rebuilt from the rows of a CVE in order. The CPE name is kept whole and
    split into its parts, so CVEs can be found by the product they name.
    """

    __tablename__ = "cve_cpe_match"

    id: int | None = Field(default=None, primary_key=True)
    cve_id: int = cve_fk()
    configuration: int
    configuration_operator: str = "OR"
    configuration_negate: bool = False
    node: int
    node_operator: str = "OR"
    node_negate: bool = False
    criteria: str
    part: str
    vendor: str = Field(index=True)
    product: str = Field(index=True)
    version: str = "*"
    update: str = "*"
    vulnerable: bool = True
    version_start_including: str | None = None
    version_start_excluding: str | None = None
    version_end_including: str | None = None
    version_end_excluding: str | None = None


class CveState(SQLModel, table=True):
    """What people decided about a CVE. One row for every CVE, created with it; a scan never writes it. Without an
    assessment the CVE is untriaged."""

    __tablename__ = "cve_state"

    cve_id: int = cve_fk(primary_key=True)
    #: A CveAssessment, kept as text like applicability.
    assessment: str | None = Field(default=None, index=True)
    rationale: str | None = None
    valid_until: date | None = None
    assessed_assets: int | None = None
    #: The CVE's content_hash when it was assessed: another one means NVD changed it since.
    assessed_hash: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None


class CveMatch(SQLModel, table=True):
    """Whether a platform runs what a CVE's content describes, for every platform the content names: a
    CveApplicability. Keyed by hashes, so a row holds for every asset of the platform and is not used once the CVE
    or the asset changes."""

    __tablename__ = "cve_match"

    cve_hash: str = Field(primary_key=True)
    platform_hash: str = Field(primary_key=True, index=True)
    verdict: str


class CvePlatform(SQLModel, table=True):
    """A platform the inventory runs that every CVE has been matched against."""

    __tablename__ = "cve_platform"

    platform_hash: str = Field(primary_key=True)
    matched_at: datetime = Field(default_factory=utcnow)


class CveEvent(SQLModel, table=True):
    """The history of a CVE: changes people made, and changes ACEX noticed."""

    __tablename__ = "cve_event"

    id: int | None = Field(default=None, primary_key=True)
    cve_id: int = cve_fk()
    at: datetime = Field(default_factory=utcnow)
    #: A user name, or "system".
    actor: str
    kind: str
    message: str

    changes: list["CveEventChange"] = Relationship(
        sa_relationship_kwargs={"cascade": "all, delete-orphan", "lazy": "selectin"}
    )


class CveEventChange(SQLModel, table=True):
    """A field an event changed, with its value before and after as text."""

    __tablename__ = "cve_event_change"

    event_id: int = Field(
        sa_column=Column(Integer, ForeignKey("cve_event.id", ondelete="CASCADE"), primary_key=True, nullable=False)
    )
    field: str = Field(primary_key=True)
    old_value: str | None = None
    new_value: str | None = None


class CveSyncState(SQLModel, table=True):
    """Bookkeeping of the CVE module, by key: e.g. the inventory that applicability was last worked out against."""

    __tablename__ = "cve_sync_state"

    key: str = Field(primary_key=True)
    value: str
    updated_at: datetime = Field(default_factory=utcnow)


class CveManualTarget(SQLModel, table=True):
    """A CPE product a person added to those CVEs are fetched for, besides the products the inventory runs."""

    __tablename__ = "cve_target"

    cpe: str = Field(primary_key=True)
    created_by: str
    created_at: datetime = Field(default_factory=utcnow)
