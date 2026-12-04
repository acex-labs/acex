"""CVE API schemas, and the CPE names of the platforms ACEX manages."""

import json
from datetime import UTC, date, datetime

import pytest
from acex_devkit.models.cpe import Cpe, CpeConfiguration, PlatformCpe
from acex_devkit.models.cve import CveCreate, CveStateUpdate, CveSyncData
from acex_devkit.models.platform import OS, Vendor
from pydantic import ValidationError


def test_create_dates_are_json_compatible_in_standard_dump():
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    payload = CveCreate(
        cve_id="CVE-2026-1234", published=timestamp, last_modified=timestamp, kev_added=date(2026, 2, 1)
    )

    data = json.loads(json.dumps(payload.model_dump()))

    assert (data["published"], data["kev_added"]) == (timestamp.isoformat(), "2026-02-01")
    assert CveCreate.model_validate(data) == payload


def test_a_sync_without_targets_means_the_inventory():
    payload = CveSyncData()

    data = json.loads(json.dumps(payload.model_dump()))

    assert data == {"targets": None}
    assert CveSyncData.model_validate(data) == payload


def test_configurations_are_read_in_nvd_spelling_and_written_in_snake_case():
    nvd = {
        "operator": "AND",
        "nodes": [
            {
                "operator": "OR",
                "negate": False,
                "cpeMatch": [
                    {
                        "vulnerable": True,
                        "criteria": "cpe:2.3:o:juniper:junos:*:*:*:*:*:*:*:*",
                        "versionEndExcluding": "22.4R3",
                        "matchCriteriaId": "ignored",
                    }
                ],
            }
        ],
    }

    configuration = CpeConfiguration.model_validate(nvd)

    match = configuration.nodes[0].matches[0]
    assert match.version_end_excluding == "22.4R3"
    dumped = configuration.model_dump()
    assert dumped["nodes"][0]["matches"][0]["version_end_excluding"] == "22.4R3"
    assert CpeConfiguration.model_validate(dumped) == configuration


def test_cpe_names_are_read_with_their_escapes_removed():
    cpe = Cpe.parse("cpe:2.3:o:Cisco:IOS:15.2\\(7\\)e3:*:*:*:*:*:*:*")
    assert (cpe.part, cpe.vendor, cpe.product, cpe.version, cpe.update) == ("o", "cisco", "ios", "15.2(7)e3", "*")
    assert cpe.match_string == "cpe:2.3:o:cisco:ios"
    with pytest.raises(ValueError):
        Cpe.parse("cpe:/o:cisco:ios")


def test_every_os_has_a_cpe_product():
    for os in OS:
        cpe = PlatformCpe.os_cpe(Vendor.cisco, os, "CBS350-24P-4G")
        assert cpe is not None, os
    assert PlatformCpe.os_cpe(Vendor.cisco, OS.cisco_business, " CBS350-24P-4G ").product == "cbs350-24p-4g_firmware"
    assert PlatformCpe.os_cpe(Vendor.cisco, OS.cisco_nxos, "N9K").match_string == "cpe:2.3:o:cisco:nx-os"


@pytest.mark.parametrize(
    "data",
    [
        {"status": "acknowledged"},
        {"status": "acknowledged", "assessment": "exception"},
        {"status": "seen", "assessment": "remediate"},
        {"status": "new", "review_by": "2027-01-01"},
        {"status": "closed"},
    ],
)
def test_state_updates_must_be_consistent(data):
    with pytest.raises(ValidationError):
        CveStateUpdate.model_validate(data)


def test_an_exception_has_a_review_date():
    update = CveStateUpdate(status="acknowledged", assessment="exception", review_by=date(2027, 1, 1))
    assert json.loads(json.dumps(update.model_dump()))["review_by"] == "2027-01-01"


@pytest.mark.parametrize(
    "data",
    [
        {"description": "no ID"},
        {"cve_id": "CVE-2000-1027", "published": "invalid"},
        {"cve_id": "CVE-2000-1027", "references": [{"tags": []}]},
    ],
)
def test_create_validates_incoming_data(data):
    with pytest.raises(ValidationError):
        CveCreate.model_validate(data)
