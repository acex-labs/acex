---
kind: fixed
title: An account the device refuses its commands is a privilege failure
---
An account that logs in but cannot reach configuration mode now makes `apply` raise `PrivilegeFailed`, as opening the session already did, and not a bare scrapli error.

A push also stops at the first command the device's command authorization (TACACS+, RADIUS) refuses, and fails with `PrivilegeFailed` naming which command of how many it was. Before, the device's "Command authorization failed." was not counted as a failure: the push went on with the lines after it, in a mode they were not written for, and ended as if it had worked.

A node whose account is refused `show running-config` is now reported as a privilege failure when it is collected, with the reason. Before, the device's "Command authorization failed." was stored as the node's observed configuration.
