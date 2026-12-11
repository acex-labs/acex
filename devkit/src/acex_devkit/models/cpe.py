"""CPE identity of the platforms ACEX manages, and the NVD criteria that name them.

A platform is named in NVD by the CPE product of its OS (``cpe:2.3:o:cisco:ios_xe``). Which product an OS is, is data
declared here, next to the OS itself: add an OS and add its product. Cisco Business firmware is the exception, named
per hardware model (``cbs350-24p-4g_firmware``), so its product is built from the model.

The criteria models read NVD's ``configurations`` as NVD writes them (camelCase) and are written back in snake_case.
"""

import re
from typing import ClassVar, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from acex_devkit.models.platform import OS, Vendor


class Cpe(BaseModel):
    """The parts of a CPE 2.3 name that identify a platform and its release."""

    #: o: operating system, h: hardware, a: application
    part: str
    vendor: str
    product: str
    version: str = "*"
    update: str = "*"

    UNESCAPED_COLON: ClassVar[re.Pattern] = re.compile(r"(?<!\\):")
    ESCAPE: ClassVar[re.Pattern] = re.compile(r"\\(.)")

    @classmethod
    def parse(cls, name: str) -> "Cpe":
        """Read a formatted CPE 2.3 name, ``cpe:2.3:o:cisco:ios:15.2\\(7\\)e3:*:...``, with its escapes removed."""
        fields = [cls.ESCAPE.sub(r"\1", f) for f in cls.UNESCAPED_COLON.split(name)]
        if len(fields) < 5 or fields[:2] != ["cpe", "2.3"]:
            raise ValueError(f"not a CPE 2.3 name: {name!r}")
        part, vendor, product, version, update = (fields[2:7] + ["*", "*"])[:5]
        return cls(
            part=part.casefold(), vendor=vendor.casefold(), product=product.casefold(), version=version, update=update
        )

    @property
    def match_string(self) -> str:
        """The name as an NVD ``virtualMatchString`` for the product: every version of it."""
        return f"cpe:2.3:{self.part}:{self.vendor}:{self.product}"


class PlatformCpe:
    """The CPE products of an asset's OS, by OS. An OS that NVD does not know has none."""

    VENDORS: ClassVar[dict[Vendor, str]] = {
        Vendor.arista: "arista",
        Vendor.cisco: "cisco",
        Vendor.fortinet: "fortinet",
        Vendor.juniper: "juniper",
        Vendor.mikrotik: "mikrotik",
        Vendor.waystream: "waystream",
    }
    #: Juniper Mist access point firmware is not here: NVD has no CPE product for it.
    PRODUCTS: ClassVar[dict[OS, str]] = {
        OS.arista_eos: "eos",
        OS.cisco_ios: "ios",
        OS.cisco_iosxe: "ios_xe",
        OS.cisco_iosxr: "ios_xr",
        OS.cisco_nxos: "nx-os",
        OS.fortinet_fortios: "fortios",
        OS.juniper_junos: "junos",
        OS.mikrotik_routeros: "routeros",
        OS.waystream_ibos: "ibos",
    }
    #: OSes whose CPE product is the hardware model's firmware.
    FIRMWARE_PER_MODEL: ClassVar[frozenset[OS]] = frozenset({OS.cisco_smb})

    @classmethod
    def os_cpe(cls, vendor: Vendor, os: OS, hardware_model: str) -> Cpe | None:
        """The CPE product of the OS the asset runs, or None for an OS NVD has no product for."""
        if os in cls.FIRMWARE_PER_MODEL:
            product = f"{hardware_model.strip().casefold()}_firmware"
        else:
            product = cls.PRODUCTS.get(os)
        if product is None:
            return None
        return Cpe(part="o", vendor=cls.VENDORS[Vendor(vendor)], product=product)

    @classmethod
    def vendor(cls, vendor: Vendor) -> str:
        return cls.VENDORS[Vendor(vendor)]


class CpeMatch(BaseModel):
    """One criterion: a CPE name, optionally with a version range, that is vulnerable or is the platform it runs on."""

    model_config = ConfigDict(populate_by_name=True)

    criteria: str
    #: False for a criterion that only names what the vulnerable product runs on or with.
    vulnerable: bool = True
    version_start_including: str | None = Field(
        default=None, validation_alias=AliasChoices("version_start_including", "versionStartIncluding")
    )
    version_start_excluding: str | None = Field(
        default=None, validation_alias=AliasChoices("version_start_excluding", "versionStartExcluding")
    )
    version_end_including: str | None = Field(
        default=None, validation_alias=AliasChoices("version_end_including", "versionEndIncluding")
    )
    version_end_excluding: str | None = Field(
        default=None, validation_alias=AliasChoices("version_end_excluding", "versionEndExcluding")
    )


class CpeNode(BaseModel):
    """Criteria combined by one operator."""

    model_config = ConfigDict(populate_by_name=True)

    operator: Literal["AND", "OR"] = "OR"
    negate: bool = False
    matches: list[CpeMatch] = Field(default_factory=list, validation_alias=AliasChoices("matches", "cpeMatch"))


class CpeConfiguration(BaseModel):
    """One vulnerable setup: its nodes combined by one operator, AND for a product running on a platform."""

    operator: Literal["AND", "OR"] = "OR"
    negate: bool = False
    nodes: list[CpeNode] = Field(default_factory=list)
