import logging
import time
from datetime import UTC, datetime, timedelta

import requests
from acex_client import Acex
from acex_devkit.models.cve import CveCreate, CveSyncData, CveSyncResult, CveTargetSynced
from acex_devkit.models.job import JobResponse

from acex_worker.handlers.base_handler import Handler

BASE_URL = "https://services.nvd.nist.gov/rest/json"
ENDPOINTS = {
    "cve": ("cves/2.0", "vulnerabilities"),
    "cpe": ("cpes/2.0", "products"),
    "cpeMatch": ("cpematch/2.0", "matchStrings"),
    "cveHistory": ("cvehistory/2.0", "cveChanges"),
    "source": ("source/2.0", "sources"),
}

MAX_WINDOW = timedelta(days=119)  # NVD rejects date ranges longer than 120 days
OVERLAP = timedelta(hours=1)  # fetched again on each sync, for changes NVD indexes late
MAX_MATCHES = 2000  # CPE matches per bulk_create: each is a row the API writes and evaluates in one request
RETRY_STATUS = (429, 500, 502, 503, 504)  # HTTP status codes that trigger a retry
log = logging.getLogger("acex_worker")


def utcnow():
    return datetime.now(UTC)


def as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso(dt):
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")


class NvdCve:
    """What ACEX keeps of one NVD CVE record."""

    #: Newest CVSS first; within a version the primary (NVD's own) score before a secondary one.
    METRICS = ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30", "cvssMetricV2")

    def __init__(self, item: dict):
        self.cve = item["cve"]

    def to_create(self) -> CveCreate:
        cve = self.cve
        metric = self.metric()
        cvss = metric.get("cvssData", {})
        return CveCreate(
            cve_id=cve["id"],
            published=self.moment(cve.get("published")),
            last_modified=self.moment(cve.get("lastModified")),
            vuln_status=cve.get("vulnStatus"),
            description=self.english(cve.get("descriptions", [])),
            cvss_version=cvss.get("version"),
            cvss_score=cvss.get("baseScore"),
            base_severity=cvss.get("baseSeverity") or metric.get("baseSeverity"),
            cvss_vector=cvss.get("vectorString"),
            cwes=[
                d["value"] for w in cve.get("weaknesses", []) for d in w.get("description", []) if d.get("lang") == "en"
            ],
            references=[{"url": r["url"], "tags": r.get("tags", [])} for r in cve.get("references", [])],
            kev_added=cve.get("cisaExploitAdd"),
            kev_due=cve.get("cisaActionDue"),
            kev_action=cve.get("cisaRequiredAction"),
            configurations=cve.get("configurations", []),
        )

    @property
    def matches(self) -> int:
        """How many CPE matches the CVE's configurations hold."""
        return sum(len(n.get("cpeMatch", [])) for c in self.cve.get("configurations", []) for n in c.get("nodes", []))

    def metric(self) -> dict:
        for key in self.METRICS:
            metrics = self.cve.get("metrics", {}).get(key)
            if metrics:
                return next((m for m in metrics if m.get("type") == "Primary"), metrics[0])
        return {}

    @staticmethod
    def english(descriptions: list[dict]) -> str | None:
        return next((d["value"] for d in descriptions if d.get("lang") == "en"), None)

    @staticmethod
    def moment(value: str | None) -> datetime | None:
        return as_utc(datetime.fromisoformat(value)) if value else None


class CveSyncHandler(Handler):
    """Bring the CVEs of CPE products up to date with NVD: a product never synced whole, after that what NVD changed
    since the last sync. Each product is reported synced when it is done, so a job that stops halfway loses only
    the product it was on."""

    @staticmethod
    def _answer(response) -> str:
        """The status NVD answered, with the reason it gives in its `message` header, e.g. "Invalid apiKey."."""
        reason = response.headers.get("message")
        return f"HTTP {response.status_code}: {reason}" if reason else f"HTTP {response.status_code}"

    def _request(self, link: str, query: dict, api_key: str | None, attempts: int = 5) -> dict:
        """GET one NVD page, retrying on stalls and 429/5xx with exponential backoff."""
        headers = {"apiKey": api_key} if api_key else {}
        for attempt in range(1, attempts + 1):
            try:
                response = requests.get(link, headers=headers, params=query, timeout=(10, 120))
                # A status outside the retry list is final: an error status raises, any other is the page.
                if response.status_code not in RETRY_STATUS:
                    if response.status_code >= 400:
                        raise RuntimeError(f"NVD refused the request: {self._answer(response)}")
                    return response.json()
                # In the retry list: keep what NVD answered for the log and, if the last attempt fails, the job.
                error = self._answer(response)
            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
            ) as exc:
                # If a connection error or timeout occurs, capture the exception name for logging and retry.
                error = exc.__class__.__name__
            if attempt == attempts:
                log.error(f"NVD request failed after {attempt} attempts: {error}")
                raise RuntimeError(f"NVD request failed after {attempts} attempts: {error}")
            # exponential backoff before retrying
            wait = 2**attempt
            log.warning(f"NVD request failed ({error}); retry {attempt}/{attempts - 1} in {wait}s")
            time.sleep(wait)
        log.error("NVD request retry loop ended unexpectedly")
        raise RuntimeError("NVD request retry loop ended unexpectedly")

    def _pages(self, product: str, params: dict, api_key: str | None, results_per_page: int = 500):
        """Yield one page of items at a time from an NVD endpoint."""
        path, items_key = ENDPOINTS[product]
        start_index = 0
        while True:
            query = {
                **params,
                "resultsPerPage": results_per_page,
                "startIndex": start_index,
            }
            data = self._request(f"{BASE_URL}/{path}", query, api_key)
            page = data[items_key]
            start_index += len(page)
            log.info(f"Fetched {start_index}/{data['totalResults']} {product} items")
            if page:
                yield page
            if not page or start_index >= data["totalResults"]:
                return
            if api_key is None:
                time.sleep(6)  # NVD limit without a key: 5 requests per 30s
            else:
                time.sleep(0.6)  # NVD limit with a key: 50 requests per 30s

    def handle(self, client: Acex, job: JobResponse) -> CveSyncResult:
        """Sync the products given, or every one the inventory runs."""
        data = CveSyncData.model_validate(job.data)
        api_key = client.cves.api_key.get()
        known = {target.cpe: target for target in client.cves.targets()}
        targets = data.targets if data.targets is not None else list(known)
        if not targets:
            log.info("No CPE products to sync CVEs for: the inventory runs none NVD knows")
        fetched = 0
        for cpe in targets:
            since = known[cpe].last_synced if cpe in known else None
            until = utcnow()
            try:
                fetched += self.sync(client, cpe, since, until, api_key)
                client.cves.target_synced(payload=CveTargetSynced(cpe=cpe, synced_at=until))
            except Exception as exc:
                # The job's error is all the user reads, so it names the product the sync stopped on.
                detail = str(exc) if isinstance(exc, self.EXPLAINED) else f"{type(exc).__name__}: {exc}"
                raise RuntimeError(f"Syncing {cpe} failed: {detail}") from exc
        return CveSyncResult(targets=targets, fetched=fetched)

    def sync(self, client: Acex, cpe: str, since: datetime | None, until: datetime, api_key: str | None) -> int:
        """Fetch one product's CVEs, all of them or those NVD changed since `since`, and store them page by page."""
        windows = [{}] if since is None else self.windows(as_utc(since) - OVERLAP, until)
        log.info(f"{cpe}: {'every CVE' if since is None else f'changes since {iso(since)}'}")
        fetched = 0
        for window in windows:
            for page in self._pages("cve", {"virtualMatchString": cpe, **window}, api_key):
                for batch in self.batches([NvdCve(item) for item in page]):
                    client.cves.bulk_create(payload=[cve.to_create() for cve in batch])
                fetched += len(page)
        return fetched

    @staticmethod
    def batches(cves: list[NvdCve]) -> list[list[NvdCve]]:
        """Split a page so no bulk_create carries more than MAX_MATCHES CPE matches; a CVE with more goes alone."""
        batches, size = [[]], 0
        for cve in cves:
            if batches[-1] and size + cve.matches > MAX_MATCHES:
                batches.append([])
                size = 0
            batches[-1].append(cve)
            size += cve.matches
        return batches

    @staticmethod
    def windows(start: datetime, end: datetime) -> list[dict]:
        """NVD's last-modified ranges from `start` to `end`, none longer than NVD accepts."""
        windows = []
        while start < end:
            stop = min(start + MAX_WINDOW, end)
            windows.append({"lastModStartDate": iso(start), "lastModEndDate": iso(stop)})
            start = stop
        return windows
