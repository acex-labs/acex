---
kind: added
title: A rollback of a run has its own request
---
`PatchRollbackRequest` names the apply run and the nodes. A rollback plan's jobs carry `restore_to`, the stored configuration to put the node back to, and `unrestorable`, what the run changed that a rollback cannot put back (`PatchRestore`). `PatchApplyResult.before` is the hash of the node's configuration from before the push, and `touched` the paths of what the push touched, by the keys of the node's configuration as well as the plan's. `PatchOutcome.failed` is a push that failed partway when no rollback was asked for.
