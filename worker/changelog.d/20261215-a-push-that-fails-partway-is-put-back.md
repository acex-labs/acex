---
kind: added
title: A push that fails partway is put back when asked
---
When the job asks for it, a failed push is followed by one attempt to put back the components it touched: the node is read again, diffed against how it was before the push, and the difference is written with the node's driver. The result says `rolled_back` only when the node then reads exactly as it did before the push. Otherwise it says `rollback_incomplete`, for instance when the push wrote a secret or set an attribute that was unset before. The result's `diff` then holds the lines of the node's masked configuration that differ from before the push, up to 40. A push that removes or changes something a rollback could not put back, such as a secret, or adds a component it could not find again, is not sent when a rollback is asked for: the result says `irreversible`, and the render result lists what. The job's error is the push's own, with a note on how the rollback went.
