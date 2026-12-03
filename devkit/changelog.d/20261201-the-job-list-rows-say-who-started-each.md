---
kind: added
audience: developer
title: The job list rows say who started each job
---
`JobSummary`, the rows of `GET /api/v1/workers/jobs`, has a new required field `created_by`, the same value as on `JobResponse`. Code that builds a `JobSummary` by hand has to set it.

The job list is answered with the new `JobPage`, a `PaginatedResponse[JobSummary]` with `sees_all`, which is false for a caller who may see only the jobs they started. Code that reads the list as a `PaginatedResponse` keeps working.
