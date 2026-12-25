---
kind: added
title: A failed push can report how its rollback went
---
`PatchApplyRequest` and `PatchApplyData` have `rollback_on_failure`, and `PatchOutcome` has `rolled_back`, `rollback_incomplete` and `irreversible`. `PatchRenderResult.irreversible` lists what a patch changes that a rollback could not undo. `JobUpdate` accepts a `result` with state failed, not only with succeeded. `PatchApplyResult.diff` holds, after a rollback that is not complete, the lines that differ from before the push.
