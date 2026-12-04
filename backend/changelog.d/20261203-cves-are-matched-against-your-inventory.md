---
kind: changed
title: CVEs are matched against your inventory and can be acknowledged
breaking: true
---
CVEs are now loaded for the operating systems your nodes run instead of a
vendor you type in: `POST /cves/sync` fetches every CVE of a platform the
first time and what NVD changed since after that, and answers the sync already
under way instead of starting a second one. Every CVE says whether it affects
you:
**affected** (with the number of assets), **not applicable** (it concerns your
platform but none of your versions or models) or **unknown** (a version is not
known yet, or NVD has not analysed the CVE). This is worked out again by
itself when a device is upgraded or added. `GET /cves/targets` shows the
products that are fetched and when each was last synced. `POST /cves/discover`
is removed.

Each CVE can be marked seen or acknowledged with an assessment: remediate, not
applicable, risk accepted or exception. An exception needs a review date. A
remediated CVE shows as resolved once nothing is affected any more. A decision
is reopened when more assets become affected than when it was made, or when
its review date passes. `GET /cves/{id}/events` shows the history.

The CVEs fetched before are removed by the upgrade: load them again.
