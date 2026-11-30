---
kind: added
title: See which merge requests wait to be merged, for each site (GitLab)
---
`GET /api/v1/git_repositories/merge_requests` lists the merge requests that are open into the branch each git repository follows, the newest first, with the repository and the site each belongs to and a link to it on GitLab. Those sent from ACEX name the user who sent them, and those opened on GitLab by hand are listed too. The enabled repositories that have a merge request token are asked. A repository whose GitLab could not be asked, for example because the token has expired, is named with the reason and the others are answered as usual.

ACEX asks each GitLab at most once a minute. To see a change within seconds, tick **Merge request events** on the repository's webhook in GitLab, next to Push events: the webhook address and the secret stay the same. Without it, a merge request that is opened or closed on GitLab shows within a minute or two, and one sent from ACEX shows at once either way. The guide has the details.
