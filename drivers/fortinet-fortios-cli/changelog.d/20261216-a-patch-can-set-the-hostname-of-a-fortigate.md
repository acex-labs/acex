---
kind: added
title: A patch can set the hostname of a FortiGate
---
Planning and applying a patch now works on a FortiGate for the hostname, the one setting the driver reads so far. It
is set with `set hostname`, and with removals on a node whose desired configuration declares none it is taken away with
`unset hostname`. Other changes are listed as not rendered, as before, and nothing is sent for them.
