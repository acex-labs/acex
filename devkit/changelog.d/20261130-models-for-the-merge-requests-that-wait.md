---
kind: added
audience: developer
title: Models for the merge requests that wait to be merged
---
New models for `GET /api/v1/git_repositories/merge_requests`: `OpenMergeRequests` (`items`, `errors`, `truncated`), `OpenMergeRequest` (`repository_id`, `repository`, `site`, `number`, `url`, `title`, `source_branch`, `target_branch`, `author`, `sent_by`, `has_conflicts`, `created_at`) and `MergeRequestListError` (`repository_id`, `repository`, `error`).
