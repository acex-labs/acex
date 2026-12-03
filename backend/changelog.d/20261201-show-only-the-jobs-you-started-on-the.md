---
kind: added
title: Show only the jobs you started on the Jobs list
---
`GET /api/v1/workers/jobs` takes `mine=true` and then lists only the jobs you started, with the total and the paging following. A batch counts for the person who started it. Each job in the list now also says who started it, in `created_by`: the user's name, or `system` for jobs ACEX starts itself.

Discovering CVEs now records your user name on the job, like every other job does, instead of an internal id. Jobs started earlier still show up under `mine=true`.
