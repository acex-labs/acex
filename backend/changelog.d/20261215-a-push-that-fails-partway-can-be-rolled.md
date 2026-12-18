---
kind: added
title: A push that fails partway can be rolled back
---
An apply can ask, with `rollback_on_failure`, for a push that fails partway to be put back as the node was before it. The job still fails, with the same error and kind of failure, and now carries a result that says whether the node reads as before again or may not. A node whose push changes a secret, which a rollback cannot put back, is not sent it, and its result says so. A failed job can keep a result for the job types that report one.
