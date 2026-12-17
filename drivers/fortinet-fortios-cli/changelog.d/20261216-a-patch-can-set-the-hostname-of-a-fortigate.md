---
kind: added
title: A patch can set the hostname of a FortiGate
---
Planning and applying a patch now works on a FortiGate for the hostname, the one setting the driver reads so far. It
is set with `set hostname`. A hostname is never removed, since a FortiGate always has one. A removal and every other
change is listed as not rendered, and nothing is sent for it.
