"""CVE API schemas, and the CPE names of the platforms ACEX manages."""

import json
from datetime import UTC, date, datetime

import pytest
from acex_devkit.models.cpe import Cpe, CpeConfiguration, PlatformCpe
from acex_devkit.models.cve import CveCreate, CveStateUpdate, CveSyncData, CveTargetCreate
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


def test_every_os_has_a_cpe_product_but_mist_firmware_which_nvd_does_not_list():
    for os in OS:
        cpe = PlatformCpe.os_cpe(Vendor.cisco, os, "CBS350-24P-4G")
        assert (cpe is None) == (os == OS.juniper_mist), os
    assert PlatformCpe.os_cpe(Vendor.cisco, OS.cisco_smb, " CBS350-24P-4G ").product == "cbs350-24p-4g_firmware"
    assert PlatformCpe.os_cpe(Vendor.cisco, OS.cisco_nxos, "N9K").match_string == "cpe:2.3:o:cisco:nx-os"


@pytest.mark.parametrize(
    "data",
    [
        {"assessment": "remediate"},
        {"assessment": "remediate", "rationale": "  "},
        {"assessment": "exception", "rationale": "lab only"},
        {"assessment": "remediate", "rationale": "upgrade", "valid_until": "2027-01-01"},
        {"valid_until": "2027-01-01"},
        {"assessment": "risk_accepted", "rationale": "lab only"},
    ],
)
def test_state_updates_must_be_consistent(data):
    with pytest.raises(ValidationError):
        CveStateUpdate.model_validate(data)


def test_an_exception_is_valid_until_a_date_and_untriaged_needs_nothing():
    update = CveStateUpdate(assessment="exception", rationale=" lab only ", valid_until=date(2027, 1, 1))
    assert json.loads(json.dumps(update.model_dump()))["valid_until"] == "2027-01-01"
    assert update.rationale == "lab only"
    assert CveStateUpdate(assessment="not_applicable", rationale="feature off").valid_until is None
    assert CveStateUpdate().assessment is None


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


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (" cpe:2.3:o:Cisco:IOS_XE_SD-WAN ", "cpe:2.3:o:cisco:ios_xe_sd-wan"),
        ("CPE:2.3:O:cisco:ios_xe_sd-wan", "cpe:2.3:o:cisco:ios_xe_sd-wan"),
        ("cpe:2.3:h:juniper:mx204", "cpe:2.3:h:juniper:mx204"),
        ("cpe:2.3:a:foo\\:bar:baz", "cpe:2.3:a:foo\\:bar:baz"),
    ],
)
def test_a_target_is_a_whole_product(given, kept):
    assert CveTargetCreate(cpe=given).cpe == kept


@pytest.mark.parametrize(
    "given",
    [
        "cpe:2.3:o:cisco:ios_xe:17.9.4a",
        "cpe:2.3:o:cisco",
        "cpe:/o:cisco:ios",
        "cpe:2.3:x:cisco:ios",
        "cpe:2.3:o:*:ios",
        "cpe:2.3:o:cisco:ios xe",
        "cpe:2.3:o:cisco:i?s",
        "cpe:2.3:o:cisco:ios\\",
    ],
)
def test_a_target_that_is_not_a_whole_product_is_refused(given):
    with pytest.raises(ValidationError):
        CveTargetCreate(cpe=given)
