---
kind: added
title: Delete a device from ZTP Discovery
---

A device that called in no longer has to stay on the Discovery list. Deleting it removes its discovery attempts and
what they reported, so a discovery that failed because the device came in under the wrong address can be cleared
instead of kept. In the API it is `DELETE /api/v1/ztp_calls/{ip}`.

A device with an approved discovery cannot be deleted (409): the asset it created and the connection of the node that
claims it rest on that approval. A device that fetches its bootstrap again shows up again.
