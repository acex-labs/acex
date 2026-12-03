---
kind: changed
audience: admin
breaking: true
title: Other people's jobs need the permission operations.jobs.all
---
There is a new permission, `operations.jobs.all`. A person who holds `operations.jobs` but not `operations.jobs.all` can list, read, queue again, cancel, delete and purge only the jobs they started. Another person's job answers 404 as if there were none, and a purge deletes only their own jobs.

This applies once `ACEX_AUTHZ_OPERATIONS_MODE` is `enforce`; `log` writes a line for each caller that would see less, and `off`, the default, changes nothing. What to do before you enforce: add `operations.jobs.all` to the roles whose people should keep seeing everyone's jobs. A role that holds `operations.*` or `*` already does; a role that lists `operations.jobs` by name does not. The roles of the Docker Compose realm, `acex-admin`, have it.

The job lists under Operations and Workflows have permissions of their own, which this does not change.
