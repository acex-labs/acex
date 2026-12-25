from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from acex_devkit.models.cve import CveTarget
from acex_devkit.models.job import JobResponse
from acex_worker.handlers.cve_sync import CveSyncHandler, NvdCve

JOB = JobResponse.model_validate(
    {
        "id": 12,
        "type": "acex.cve.sync",
        "data": {"targets": ["cpe:2.3:o:cisco:ios_xe"]},
        "state": "running",
        "created_by": "system",
        "created_at": "2026-01-01T00:00:00Z",
    }
)


def nvd_item(cve_id: str = "CVE-2026-1234") -> dict:
    return {
        "cve": {
            "id": cve_id,
            "published": "2026-01-01T01:00:00+01:00",
            "lastModified": "2026-01-01T00:00:00Z",
            "descriptions": [{"lang": "en", "value": "Example vulnerability"}],
            "metrics": {
                "cvssMetricV31": [
                    {
                        "cvssData": {
                            "version": "3.1",
                            "baseScore": 8.1,
                            "baseSeverity": "HIGH",
                            "vectorString": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N",
                        }
                    }
                ],
            },
        }
    }


def test_nvd_item_is_normalized_to_the_backend_create_schema():
    item = nvd_item()
    item["cve"] |= {
        "vulnStatus": "Analyzed",
        "weaknesses": [{"description": [{"lang": "en", "value": "CWE-787"}]}],
        "references": [{"url": "https://example.com/advisory", "tags": ["Vendor Advisory"]}],
        "cisaExploitAdd": "2026-01-05",
        "cisaActionDue": "2026-01-26",
        "cisaRequiredAction": "Apply updates",
        "configurations": [
            {"nodes": [{"operator": "OR", "cpeMatch": [{"vulnerable": True, "criteria": "cpe:2.3:o:cisco:ios_xe:*"}]}]}
        ],
    }

    result = NvdCve(item).to_create()

    assert result.cve_id == "CVE-2026-1234"
    assert result.published == datetime(2026, 1, 1, tzinfo=UTC)
    assert result.last_modified == datetime(2026, 1, 1, tzinfo=UTC)
    assert (result.vuln_status, result.description) == ("Analyzed", "Example vulnerability")
    assert (result.cvss_version, result.cvss_score, result.base_severity) == ("3.1", 8.1, "HIGH")
    assert result.cvss_vector == "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N"
    assert result.cwes == ["CWE-787"]
    assert result.references[0].tags == ["Vendor Advisory"]
    assert (str(result.kev_added), str(result.kev_due), result.kev_action) == (
        "2026-01-05",
        "2026-01-26",
        "Apply updates",
    )
    assert result.configurations[0].nodes[0].matches[0].criteria == "cpe:2.3:o:cisco:ios_xe:*"


def test_nvd_v2_severity_is_read_from_metric():
    item = nvd_item()
    item["cve"]["metrics"] = {
        "cvssMetricV2": [
            {
                "cvssData": {"baseScore": 7.5},
                "baseSeverity": "HIGH",
            }
        ]
    }

    result = NvdCve(item).to_create()

    assert result.cvss_score == 7.5
    assert result.base_severity == "HIGH"


def test_the_primary_score_wins_over_a_secondary_one():
    item = nvd_item()
    item["cve"]["metrics"] = {
        "cvssMetricV31": [
            {"type": "Secondary", "cvssData": {"baseScore": 5.0, "baseSeverity": "MEDIUM"}},
            {"type": "Primary", "cvssData": {"baseScore": 9.8, "baseSeverity": "CRITICAL"}},
        ]
    }

    assert NvdCve(item).to_create().cvss_score == 9.8


IOS_XE = CveTarget(cpe="cpe:2.3:o:cisco:ios_xe", vendor="cisco", os="cisco_iosxe")
JUNOS = CveTarget(cpe="cpe:2.3:o:juniper:junos", vendor="juniper", os="juniper_junos")


def sync_client(*targets, key="backend-key"):
    return SimpleNamespace(
        cves=SimpleNamespace(
            api_key=SimpleNamespace(get=Mock(return_value=key)),
            targets=Mock(return_value=list(targets)),
            bulk_create=Mock(),
            target_synced=Mock(),
        )
    )


def test_a_product_never_synced_is_fetched_whole_and_reported_synced(monkeypatch):
    handler = CveSyncHandler()
    fetched = []
    monkeypatch.setattr(
        handler, "_pages", lambda product, params, key: fetched.append((params, key)) or iter([[nvd_item()]])
    )
    client = sync_client(IOS_XE)

    result = handler.handle(client, JOB)

    assert fetched == [({"virtualMatchString": "cpe:2.3:o:cisco:ios_xe"}, "backend-key")]
    [stored] = client.cves.bulk_create.call_args_list
    assert stored.kwargs["payload"][0].cve_id == "CVE-2026-1234"
    [synced] = client.cves.target_synced.call_args_list
    assert synced.kwargs["payload"].cpe == "cpe:2.3:o:cisco:ios_xe"
    assert (result.targets, result.fetched) == (["cpe:2.3:o:cisco:ios_xe"], 1)


def matched_item(cve_id: str, matches: int) -> dict:
    item = nvd_item(cve_id)
    criteria = [{"vulnerable": True, "criteria": "cpe:2.3:o:juniper:junos:*"}] * matches
    item["cve"]["configurations"] = [{"nodes": [{"operator": "OR", "cpeMatch": criteria}]}]
    return item


def test_matches_counts_cpe_matches_across_configurations_and_nodes():
    item = matched_item("CVE-2026-1", 3)
    item["cve"]["configurations"].append({"nodes": [{"cpeMatch": [{}, {}]}, {"cpeMatch": [{}]}]})

    assert NvdCve(item).matches == 6
    assert NvdCve(nvd_item()).matches == 0


def test_a_page_is_split_so_no_batch_carries_more_than_max_matches(monkeypatch):
    monkeypatch.setattr("acex_worker.handlers.cve_sync.MAX_MATCHES", 10)
    cves = [NvdCve(matched_item(f"CVE-2026-{n}", size)) for n, size in enumerate([4, 6, 1, 12, 0, 9])]

    batches = CveSyncHandler.batches(cves)

    assert [[cve.matches for cve in batch] for batch in batches] == [[4, 6], [1], [12], [0, 9]]


def test_cves_without_matches_stay_in_one_batch():
    cves = [NvdCve(nvd_item(f"CVE-2026-{n}")) for n in range(500)]

    assert [len(batch) for batch in CveSyncHandler.batches(cves)] == [500]


def test_a_page_is_stored_in_batches(monkeypatch):
    monkeypatch.setattr("acex_worker.handlers.cve_sync.MAX_MATCHES", 10)
    handler = CveSyncHandler()
    page = [matched_item("CVE-2026-1", 8), matched_item("CVE-2026-2", 8), matched_item("CVE-2026-3", 2)]
    monkeypatch.setattr(handler, "_pages", lambda _product, _params, _key: iter([page]))
    client = sync_client(JUNOS)

    result = handler.handle(client, JOB.model_copy(update={"data": {"targets": [JUNOS.cpe]}}))

    stored = [[cve.cve_id for cve in call.kwargs["payload"]] for call in client.cves.bulk_create.call_args_list]
    assert stored == [["CVE-2026-1"], ["CVE-2026-2", "CVE-2026-3"]]
    assert result.fetched == 3


def test_a_synced_product_fetches_what_nvd_changed_since_in_accepted_windows(monkeypatch):
    handler = CveSyncHandler()
    last_synced = datetime.now(UTC) - timedelta(days=200)
    windows = []
    monkeypatch.setattr(handler, "_pages", lambda _product, params, _key: windows.append(params) or iter(()))

    handler.handle(sync_client(IOS_XE.model_copy(update={"last_synced": last_synced})), JOB)

    assert len(windows) == 2
    starts = [datetime.fromisoformat(w["lastModStartDate"]) for w in windows]
    ends = [datetime.fromisoformat(w["lastModEndDate"]) for w in windows]
    assert starts[0] == (last_synced - timedelta(hours=1)).replace(microsecond=0)
    assert starts[1] == ends[0]
    assert all(end - start <= timedelta(days=119) for start, end in zip(starts, ends, strict=True))
    assert "pubStartDate" not in windows[0]


def test_without_targets_every_product_the_inventory_runs_is_synced(monkeypatch):
    handler = CveSyncHandler()
    job = JobResponse.model_validate({**JOB.model_dump(mode="json"), "data": {}})
    fetched = []
    monkeypatch.setattr(handler, "_pages", lambda _product, params, _key: fetched.append(params) or iter(()))
    client = sync_client(IOS_XE, JUNOS)

    result = handler.handle(client, job)

    assert [p["virtualMatchString"] for p in fetched] == [IOS_XE.cpe, JUNOS.cpe]
    assert [c.kwargs["payload"].cpe for c in client.cves.target_synced.call_args_list] == [IOS_XE.cpe, JUNOS.cpe]
    assert result.targets == [IOS_XE.cpe, JUNOS.cpe]


def test_a_product_that_fails_is_not_reported_synced(monkeypatch):
    handler = CveSyncHandler()
    monkeypatch.setattr(handler, "_pages", Mock(side_effect=RuntimeError("NVD down")))
    client = sync_client(IOS_XE)

    with pytest.raises(RuntimeError, match="NVD down"):
        handler.handle(client, JOB)

    client.cves.target_synced.assert_not_called()


def test_a_failing_product_is_named_in_the_error_and_the_ones_before_it_stay_synced(monkeypatch):
    handler = CveSyncHandler()
    job = JobResponse.model_validate({**JOB.model_dump(mode="json"), "data": {}})

    def pages(_product, params, _key):
        if params["virtualMatchString"] == JUNOS.cpe:
            raise RuntimeError("NVD refused the request: HTTP 404: Invalid apiKey.")
        return iter(())

    monkeypatch.setattr(handler, "_pages", pages)
    client = sync_client(IOS_XE, JUNOS)

    with pytest.raises(RuntimeError) as failure:
        handler.handle(client, job)

    assert str(failure.value) == f"Syncing {JUNOS.cpe} failed: NVD refused the request: HTTP 404: Invalid apiKey."
    assert [c.kwargs["payload"].cpe for c in client.cves.target_synced.call_args_list] == [IOS_XE.cpe]


def test_an_unexplained_error_keeps_its_type_when_the_product_is_named(monkeypatch):
    handler = CveSyncHandler()
    monkeypatch.setattr(handler, "_pages", Mock(side_effect=KeyError("totalResults")))

    with pytest.raises(RuntimeError) as failure:
        handler.handle(sync_client(IOS_XE), JOB)

    assert str(failure.value) == f"Syncing {IOS_XE.cpe} failed: KeyError: 'totalResults'"


def test_a_failure_to_report_a_product_synced_names_it_too():
    handler = CveSyncHandler()
    handler.sync = Mock(return_value=0)
    client = sync_client(IOS_XE)
    client.cves.target_synced.side_effect = ValueError("backend said no")

    with pytest.raises(RuntimeError, match=f"Syncing {IOS_XE.cpe} failed: backend said no"):
        handler.handle(client, JOB)


@pytest.mark.parametrize("key, delay", [("backend-key", 0.6), (None, 6)])
def test_pagination_uses_the_fetched_key_for_headers_and_rate_limit(monkeypatch, key, delay):
    handler = CveSyncHandler()
    get = Mock(
        side_effect=[
            SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {
                    "vulnerabilities": [nvd_item()],
                    "totalResults": 2,
                },
            ),
            SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {
                    "vulnerabilities": [nvd_item("CVE-2026-5678")],
                    "totalResults": 2,
                },
            ),
        ]
    )
    sleep = Mock()
    monkeypatch.setattr("acex_worker.handlers.cve_sync.requests.get", get)
    monkeypatch.setattr("acex_worker.handlers.cve_sync.time.sleep", sleep)

    pages = list(handler._pages("cve", {}, key))

    assert len(pages) == 2
    assert [call.kwargs["params"]["startIndex"] for call in get.call_args_list] == [0, 1]
    assert all(call.kwargs["headers"] == ({"apiKey": key} if key else {}) for call in get.call_args_list)
    sleep.assert_called_once_with(delay)


def test_sync_does_not_hide_backend_key_fetch_errors(monkeypatch):
    handler = CveSyncHandler()
    fetch_pages = Mock()
    monkeypatch.setattr(handler, "_pages", fetch_pages)
    client = SimpleNamespace(
        cves=SimpleNamespace(
            api_key=SimpleNamespace(get=Mock(side_effect=RuntimeError("Backend unavailable"))),
        )
    )

    with pytest.raises(RuntimeError, match="Backend unavailable"):
        handler.handle(client, JOB)

    fetch_pages.assert_not_called()


def test_request_preserves_key_when_retrying(monkeypatch):
    get = Mock(
        side_effect=[
            requests.exceptions.Timeout(),
            SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: {"ok": True}),
        ]
    )
    monkeypatch.setattr("acex_worker.handlers.cve_sync.requests.get", get)
    monkeypatch.setattr("acex_worker.handlers.cve_sync.time.sleep", lambda _seconds: None)

    assert CveSyncHandler()._request("https://nvd.example", {}, "backend-key") == {"ok": True}
    assert get.call_count == 2
    assert all(call.kwargs["headers"] == {"apiKey": "backend-key"} for call in get.call_args_list)


def nvd_answer(status, message=None):
    return SimpleNamespace(status_code=status, headers={"message": message} if message else {})


def test_a_refused_request_says_what_nvd_answered_and_is_not_retried(monkeypatch):
    get = Mock(return_value=nvd_answer(404, "Invalid apiKey."))
    monkeypatch.setattr("acex_worker.handlers.cve_sync.requests.get", get)

    with pytest.raises(RuntimeError) as failure:
        CveSyncHandler()._request("https://nvd.example", {}, "bad-key")

    assert str(failure.value) == "NVD refused the request: HTTP 404: Invalid apiKey."
    assert get.call_count == 1


def test_a_refusal_without_a_reason_gives_the_status(monkeypatch):
    monkeypatch.setattr("acex_worker.handlers.cve_sync.requests.get", Mock(return_value=nvd_answer(403)))

    with pytest.raises(RuntimeError) as failure:
        CveSyncHandler()._request("https://nvd.example", {}, None)

    assert str(failure.value) == "NVD refused the request: HTTP 403"


def test_giving_up_after_retries_says_what_nvd_last_answered(monkeypatch):
    get = Mock(return_value=nvd_answer(503, "Service Unavailable"))
    monkeypatch.setattr("acex_worker.handlers.cve_sync.requests.get", get)
    monkeypatch.setattr("acex_worker.handlers.cve_sync.time.sleep", lambda _seconds: None)

    with pytest.raises(RuntimeError) as failure:
        CveSyncHandler()._request("https://nvd.example", {}, None)

    assert str(failure.value) == "NVD request failed after 5 attempts: HTTP 503: Service Unavailable"
    assert get.call_count == 5
